"""MCP OAuth (TEMPA-092): registered clients, grants, authorization codes and refresh tokens.

- **Clients** register themselves (RFC 7591): public clients only, redirect URIs `https` or loopback `http`.
  A global, system-only table: nobody is signed in when a client registers.
- **Grants**: a person's consent to a client in one tenant. Created at the consent page with the authorization
  code's hash (`pending`), `active` once the code is redeemed, `revoked` by the client (RFC 7009), by a reused
  code or refresh token, or when the person disconnects. Every MCP access token names its grant, and the
  grant is checked on every use, so revoking it ends access at once.
- **Refresh tokens** (`offline_access`) are stored hashed and rotate on every use; a used one coming back
  revokes the grant (reuse detection). None outlives its grant (`TEMPA_MCP_SESSION_DAYS`).
- **Login policy** (TEMPA-067): the grant keeps the login it was made with (`provider`, `login_mfa`); every
  token and every `/mcp` request checks the tenant's policy as it is then, and with a stored policy the
  connection ends `session_hours` after the consent (`connection_ends`).

Lookups by a code or refresh token happen before the tenant is known (the token is all the client presents):
reviewed system contexts, after which the session is bound to the grant's tenant.
"""

import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth import mcp_oauth as oauth
from tempa_api.auth.tokens import hash_secret, new_secret
from tempa_api.config import Settings
from tempa_api.db.models import McpClient, McpGrant, McpRefreshToken, User
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.services import tenant_settings
from tempa_api.services.accounts import member_in, tenants_of
from tempa_api.services.login_policy import LoginPolicy
from tempa_api.services.tenant_status import TenantInactive, ensure_active
from tempa_api.tenancy import home_tenant

UNUSED_CLIENT_HOURS = 24
GRANT_TYPES = ("authorization_code", "refresh_token")


def now() -> datetime:
    return datetime.now(UTC)


class OAuthError(Exception):
    """An OAuth error answer: `error` is the RFC code, `description` safe to show."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


# --- clients (RFC 7591) -------------------------------------------------------------------------------------


def _metadata_error(description: str) -> OAuthError:
    return OAuthError("invalid_client_metadata", description)


def _strings(metadata: dict[str, Any], key: str) -> list[str] | None:
    value = metadata.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _metadata_error(f"{key} must be a list of strings")
    return value


def _optional_text(metadata: dict[str, Any], key: str) -> str | None:
    value = metadata.get(key)
    return value[:200] if isinstance(value, str) and value else None


def register_client(session: Session, settings: Settings, metadata: dict[str, Any]) -> McpClient:
    """Validate a registration request and store the client. Public clients only: no secret is issued, and
    `token_endpoint_auth_method` must be `none` (or absent)."""
    uris = _strings(metadata, "redirect_uris")
    if not uris:
        raise OAuthError("invalid_redirect_uri", "redirect_uris is required")
    if len(uris) > oauth.MAX_REDIRECT_URIS:
        raise OAuthError("invalid_redirect_uri", f"at most {oauth.MAX_REDIRECT_URIS} redirect URIs")
    try:
        checked = [oauth.check_redirect_uri(u) for u in uris]
    except oauth.InvalidRedirectUri as exc:
        raise OAuthError("invalid_redirect_uri", str(exc)) from exc
    method = metadata.get("token_endpoint_auth_method")
    if method not in (None, "none"):
        raise _metadata_error("only public clients: token_endpoint_auth_method must be none")
    grant_types = _strings(metadata, "grant_types")
    if grant_types is not None and (
        not set(grant_types) <= set(GRANT_TYPES) or "authorization_code" not in grant_types
    ):
        raise _metadata_error("grant_types: authorization_code, optionally refresh_token")
    response_types = _strings(metadata, "response_types")
    if response_types is not None and set(response_types) != {"code"}:
        raise _metadata_error("response_types: code")
    scope_value = metadata.get("scope")
    if scope_value is not None and not isinstance(scope_value, str):
        raise _metadata_error("scope must be a string")
    try:
        scope = " ".join(oauth.parse_scope(scope_value))
    except oauth.InvalidScope as exc:
        raise _metadata_error(str(exc)) from exc
    client = McpClient(
        id=f"tmc_{secrets.token_urlsafe(24)}",
        name=oauth.client_name(metadata.get("client_name")),
        redirect_uris=checked,
        scope=scope,
        software_id=_optional_text(metadata, "software_id"),
        software_version=_optional_text(metadata, "software_version"),
        created_at=now(),
    )
    with system_context(session, "mcp oauth: registered clients"):
        _prune_unused(session)
        if (session.scalar(select(func.count()).select_from(McpClient)) or 0) >= settings.mcp_max_clients:
            raise OAuthError(
                "temporarily_unavailable", "too many registered clients; try again later", status=503
            )
        session.add(client)
        session.commit()
    # Nobody is signed in and no tenant is involved: the installation's own log, the home tenant's.
    bind_tenant(session, home_tenant(settings))
    audit.record(
        session,
        tenant_id=home_tenant(settings),
        actor="anonymous",
        action=audit.Action.MCP_CLIENT_REGISTER,
        target=client.id,
        channel="mcp",
        details={"client_name": client.name, "redirect_uris": checked, "software_id": client.software_id},
    )
    session.commit()
    return client


def _prune_unused(session: Session) -> None:
    """Registrations that never led to a consent within a day: a client registers again when it needs to."""
    session.execute(
        delete(McpClient).where(
            McpClient.last_used_at.is_(None),
            McpClient.created_at < now() - timedelta(hours=UNUSED_CLIENT_HOURS),
            ~exists().where(McpGrant.client_id == McpClient.id),
        )
    )


def find_client(session: Session, client_id: str | None) -> McpClient | None:
    if not client_id or len(client_id) > 64:
        return None
    with system_context(session, "mcp oauth: registered clients"):
        return session.get(McpClient, client_id)


def client_json(client: McpClient) -> dict[str, Any]:
    """The registration response (RFC 7591 §3.2.1): everything the client registered, no secret."""
    return {
        "client_id": client.id,
        "client_id_issued_at": int(client.created_at.timestamp()),
        "client_name": client.name,
        "redirect_uris": list(client.redirect_uris),
        "grant_types": list(GRANT_TYPES),
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": client.scope,
    } | ({"software_id": client.software_id} if client.software_id else {})


def list_clients(session: Session) -> list[dict[str, Any]]:
    """Every registered client for the operators, newest first, with how many connections it has (counts
    across tenants, no people)."""
    with system_context(session, "operator: MCP clients"):
        active = (
            select(McpGrant.client_id, func.count().label("n"))
            .where(McpGrant.status == "active", McpGrant.expires_at > now())
            .group_by(McpGrant.client_id)
            .subquery()
        )
        rows = session.execute(
            select(McpClient, active.c.n)
            .outerjoin(active, active.c.client_id == McpClient.id)
            .order_by(McpClient.created_at.desc())
        ).all()
        return [
            {
                "client_id": c.id,
                "client_name": c.name,
                "redirect_uris": list(c.redirect_uris),
                "software_id": c.software_id,
                "software_version": c.software_version,
                "created_at": c.created_at.isoformat(),
                "last_used_at": c.last_used_at.isoformat() if c.last_used_at else None,
                "active_connections": int(n or 0),
            }
            for c, n in rows
        ]


def _touch_client(session: Session, client_id: str) -> None:
    with system_context(session, "mcp oauth: registered clients"):
        client = session.get(McpClient, client_id)
        if client is not None:
            client.last_used_at = now()


# --- the consent: a grant and its code ----------------------------------------------------------------------


def create_grant(
    session: Session,
    settings: Settings,
    request: oauth.AuthorizationRequest,
    user: User,
    *,
    provider: str,
    mfa: bool,
    client: McpClient,
    also: Sequence[str] = (),
) -> str:
    """The person allowed the client: a pending grant in their tenant (the session is bound to it), with the
    login it was made with (`provider`, `mfa`: the tenant's login policy checks it at every token and
    request), and the authorization code for the client, returned once (only its hash is stored). `also`: the
    person's other tenants they allowed it to switch to (#579); any they do not belong to are left out."""
    assert user.account_id is not None
    own = {m.tenant_id for m in tenants_of(session, user.account_id)}
    allowed = sorted({user.tenant_id} | (set(also) & own))
    raw, digest = new_secret("tmac")
    current = now()
    offline = oauth.SCOPE_OFFLINE in request.scope.split()
    lasts = (
        timedelta(days=settings.mcp_session_days)
        if offline
        else timedelta(seconds=oauth.CODE_TTL_SECONDS + settings.mcp_access_token_ttl_seconds)
    )
    grant = McpGrant(
        tenant_id=user.tenant_id,
        user_id=user.id,
        account_id=user.account_id,
        client_id=client.id,
        provider=provider,
        login_mfa=mfa,
        scope=request.scope,
        resource=request.resource,
        status="pending",
        code_hash=digest,
        code_challenge=request.code_challenge,
        redirect_uri=request.redirect_uri,
        code_expires_at=current + timedelta(seconds=oauth.CODE_TTL_SECONDS),
        expires_at=current + lasts,
        consented_tenants=allowed,
    )
    session.add(grant)
    session.flush()
    audit.record(
        session,
        tenant_id=user.tenant_id,
        actor=user.email,
        action=audit.Action.MCP_AUTHORIZE,
        target=client.id,
        channel="mcp",
        details={
            "client_name": client.name,
            "scope": request.scope,
            "redirect_host": oauth.redirect_host(request.redirect_uri),
            "provider": provider,
            "grant": str(grant.id),
            "tenants": allowed,
        },
    )
    _touch_client(session, client.id)
    session.commit()
    return raw


# --- the token endpoint -------------------------------------------------------------------------------------


def _invalid_grant(description: str) -> OAuthError:
    return OAuthError("invalid_grant", description)


def revoke_grant(
    session: Session, grant: McpGrant, *, actor: str, reason: str, channel: str | None = "mcp"
) -> None:
    """End a connection: its refresh tokens are deleted, and its access tokens stop at their next use. The
    session is bound to the grant's tenant. Does not commit. `channel` None: the request's own (a person
    disconnecting in tempa-web is `api`, through the MCP server `mcp`); else the OAuth endpoints' `mcp`."""
    if grant.status == "revoked":
        return
    grant.status = "revoked"
    grant.revoked_at = now()
    grant.revoked_reason = reason
    session.execute(delete(McpRefreshToken).where(McpRefreshToken.grant_id == grant.id))
    audit.record(
        session,
        tenant_id=grant.tenant_id,
        actor=actor,
        action=audit.Action.MCP_TOKEN_REVOKE,
        target=grant.client_id,
        channel=channel,
        details={"grant": str(grant.id), "reason": reason, "user": str(grant.user_id)},
    )


def _user_of(session: Session, grant: McpGrant) -> User:
    user = session.get(User, grant.user_id)
    if user is None or user.tenant_id != grant.tenant_id or user.account_id != grant.account_id:
        raise _invalid_grant("the user no longer exists")
    return user


def _active_tenant(session: Session, tenant_id: str) -> None:
    try:
        ensure_active(session, tenant_id)
    except TenantInactive as exc:
        raise _invalid_grant(str(exc)) from exc


def connection_ends(grant: McpGrant, policy: LoginPolicy | None) -> datetime:
    """When a connection ends: its own end (`TEMPA_MCP_SESSION_DAYS` with `offline_access`), and, when the
    tenant stores a login policy, its `session_hours` after the consent, as a web sign-in ends that long after
    it began (`sat`, TEMPA-067). Without a stored policy MCP connections keep their own lifetime."""
    if policy is None:
        return grant.expires_at
    return min(grant.expires_at, grant.created_at + timedelta(hours=policy.session_hours))


def _ended(policy: LoginPolicy | None) -> str:
    if policy is None:
        return "this MCP connection expired; connect again"
    return f"This Tempa organisation asks to sign in again every {policy.session_hours} hours; connect again."


def _login_allowed(session: Session, settings: Settings, grant: McpGrant) -> datetime:
    """The tenant's login policy as it is now (TEMPA-067), for a token: the connection's login must still be
    allowed (with proven MFA where required), and its session not over. When the connection ends."""
    if refused := tenant_settings.login_refusal(
        session, settings, grant.tenant_id, grant.provider, grant.login_mfa
    ):
        raise _invalid_grant(str(refused))
    policy = tenant_settings.load(session, settings, grant.tenant_id).login_policy
    ends = connection_ends(grant, policy)
    if ends <= now():
        raise _invalid_grant(_ended(policy))
    return ends


def _tokens(
    session: Session, settings: Settings, grant: McpGrant, user: User, scope: str, *, ends: datetime
) -> dict[str, Any]:
    """An access token and, with `offline_access`, a refresh token; neither outlives `ends`."""
    remaining = int((ends - now()).total_seconds())
    access, ttl = oauth.issue_access_token(
        settings,
        user_id=user.id,
        tenant_id=grant.tenant_id,
        account_id=grant.account_id,
        client_id=grant.client_id,
        grant_id=grant.id,
        scope=scope,
        ttl=max(1, min(settings.mcp_access_token_ttl_seconds, remaining)),
    )
    body: dict[str, Any] = {"access_token": access, "token_type": "Bearer", "expires_in": ttl, "scope": scope}
    if oauth.SCOPE_OFFLINE in grant.scope.split():
        raw, digest = new_secret("tmrt")
        session.add(
            McpRefreshToken(tenant_id=grant.tenant_id, grant_id=grant.id, token_hash=digest, expires_at=ends)
        )
        body["refresh_token"] = raw
    return body


def redeem_code(
    session: Session,
    settings: Settings,
    *,
    code: str,
    client_id: str,
    redirect_uri: str | None,
    code_verifier: str | None,
    resource: str | None,
) -> dict[str, Any]:
    """`grant_type=authorization_code`: the code works once, for its client, its redirect URI and the PKCE
    verifier of its challenge. A code presented again revokes the grant it led to (RFC 6749 §4.1.2)."""
    with system_context(session, "mcp oauth: authorization code"):
        grant = session.scalar(
            select(McpGrant).where(McpGrant.code_hash == hash_secret(code)).with_for_update()
        )
    if grant is None:
        raise _invalid_grant("unknown authorization code")
    bind_tenant(session, grant.tenant_id)
    if grant.status != "pending":
        revoke_grant(session, grant, actor=f"client:{grant.client_id}", reason="authorization code reused")
        session.commit()
        raise _invalid_grant("this authorization code was already used")
    if grant.code_expires_at < now():
        raise _invalid_grant("the authorization code expired")
    if grant.client_id != client_id:
        raise _invalid_grant("the authorization code was issued to another client")
    if redirect_uri != grant.redirect_uri:
        raise _invalid_grant("redirect_uri does not match the authorization request")
    if not oauth.pkce_matches(grant.code_challenge, code_verifier):
        raise _invalid_grant("the code verifier does not match (PKCE S256)")
    if resource is not None and not (resource.rstrip("/") == grant.resource):
        raise OAuthError("invalid_target", "resource does not match the authorization request")
    _active_tenant(session, grant.tenant_id)
    ends = _login_allowed(session, settings, grant)
    user = _user_of(session, grant)
    grant.status = "active"
    grant.last_used_at = now()
    body = _tokens(session, settings, grant, user, grant.scope, ends=ends)
    _touch_client(session, grant.client_id)
    session.commit()
    return body


def refresh(
    session: Session,
    settings: Settings,
    *,
    refresh_token: str,
    client_id: str,
    scope: str | None,
    resource: str | None,
) -> dict[str, Any]:
    """`grant_type=refresh_token`: a new access token and a new refresh token; the old one is spent. A spent
    one coming back means someone holds a copy: the whole grant is revoked."""
    with system_context(session, "mcp oauth: refresh token lookup"):
        token = session.scalar(
            select(McpRefreshToken)
            .where(McpRefreshToken.token_hash == hash_secret(refresh_token))
            .with_for_update()
        )
        grant = session.get(McpGrant, token.grant_id) if token is not None else None
    if token is None or grant is None:
        raise _invalid_grant("unknown refresh token")
    bind_tenant(session, grant.tenant_id)
    if grant.client_id != client_id:
        raise _invalid_grant("the refresh token was issued to another client")
    if grant.status != "active":
        raise _invalid_grant("this connection was revoked; sign in again")
    if token.used_at is not None:
        revoke_grant(session, grant, actor=f"client:{grant.client_id}", reason="refresh token reused")
        session.commit()
        raise _invalid_grant("this refresh token was already used; sign in again")
    if token.expires_at < now():
        raise _invalid_grant("the connection expired; sign in again")
    if resource is not None and resource.rstrip("/") != grant.resource:
        raise OAuthError("invalid_target", "resource does not match the grant")
    try:
        narrowed = oauth.narrowed(grant.scope, scope)
    except oauth.InvalidScope as exc:
        raise OAuthError("invalid_scope", str(exc)) from exc
    _active_tenant(session, grant.tenant_id)
    ends = _login_allowed(session, settings, grant)  # the policy as it is now, and its session_hours
    user = _user_of(session, grant)
    token.used_at = now()
    grant.last_used_at = now()
    body = _tokens(session, settings, grant, user, narrowed, ends=ends)
    session.commit()
    return body


# --- revocation (RFC 7009) ----------------------------------------------------------------------------------


def revoke(session: Session, settings: Settings, *, token: str, client_id: str | None) -> None:
    """Revoke the connection a refresh or access token belongs to, when that token was issued to `client_id`.
    Unknown, expired and other clients' tokens change nothing (and the answer is the same)."""
    grant: McpGrant | None = None
    with system_context(session, "mcp oauth: revocation lookup"):
        row = session.scalar(select(McpRefreshToken).where(McpRefreshToken.token_hash == hash_secret(token)))
        if row is not None:
            grant = session.get(McpGrant, row.grant_id)
    if grant is None and oauth.is_mcp_token(settings, token):
        try:
            claims = oauth.verify_access_token(settings, token)
        except oauth.InvalidMcpToken:
            return
        bind_tenant(session, claims.tenant_id)
        grant = session.get(McpGrant, claims.grant_id)
    if grant is None or grant.client_id != client_id:
        return
    bind_tenant(session, grant.tenant_id)
    revoke_grant(session, grant, actor=f"client:{grant.client_id}", reason="revoked by the client")
    session.commit()


# --- a person's own connections (TEMPA-099) -----------------------------------------------------------------

DISCONNECTED = "disconnected by the person"


def _connection_json(grant: McpGrant, client: McpClient | None, ends: datetime) -> dict[str, Any]:
    return {
        "id": str(grant.id),
        "client_id": grant.client_id,
        "client_name": client.name if client is not None else "MCP client",
        "redirect_host": oauth.redirect_host(grant.redirect_uri),
        "scopes": grant.scope.split(),
        "provider": grant.provider,
        "connected_at": grant.created_at.isoformat(),
        "last_used_at": grant.last_used_at.isoformat() if grant.last_used_at else None,
        "ends_at": ends.isoformat(),
        "status": grant.status,
    }


def connections_of(
    session: Session, settings: Settings, tenant_id: str, user_id: uuid.UUID
) -> list[dict[str, Any]]:
    """The person's live MCP connections in `tenant_id` (the session is bound to it), newest first: the
    client as it calls itself, where the browser went back to, the scopes, the login, when it was made, last
    used, and when it ends (the tenant's login policy included). No tokens, no codes."""
    policy = tenant_settings.load(session, settings, tenant_id).login_policy
    grants = session.scalars(
        select(McpGrant)
        .where(McpGrant.user_id == user_id, McpGrant.status == "active")
        .order_by(McpGrant.created_at.desc())
    )
    found = []
    for grant in grants:
        ends = connection_ends(grant, policy)
        if ends > now():
            found.append(_connection_json(grant, find_client(session, grant.client_id), ends))
    return found


class NoConnection(Exception):
    """No live connection of this person by that id (404)."""


def disconnect(
    session: Session, settings: Settings, tenant_id: str, user_id: uuid.UUID, connection_id: str, actor: str
) -> dict[str, Any]:
    """End one of the person's own connections (the session is bound to `tenant_id`): its refresh tokens go,
    its access tokens stop at their next use, the client must sign in again. Audited `mcp.token_revoke`."""
    try:
        grant = session.get(McpGrant, uuid.UUID(connection_id), with_for_update=True)
    except ValueError:
        grant = None
    if grant is None or grant.user_id != user_id or grant.status != "active":
        raise NoConnection(connection_id)
    revoke_grant(session, grant, actor=actor, reason=DISCONNECTED, channel=None)
    session.commit()
    policy = tenant_settings.load(session, settings, tenant_id).login_policy
    return _connection_json(grant, find_client(session, grant.client_id), connection_ends(grant, policy))


# --- every member's connections, for the tenant's platform owners -------------------------------------------

DISCONNECTED_BY_OWNER = "disconnected by a platform owner"


def _with_person(found: dict[str, Any], user: User | None) -> dict[str, Any]:
    person = {"email": user.email, "name": user.name} if user is not None else None
    return found | {"person": person}


def tenant_connections(session: Session, settings: Settings, tenant_id: str) -> list[dict[str, Any]]:
    """Every member's live MCP connections in `tenant_id` (the session is bound to it), newest first: as
    `connections_of`, plus the person it acts as. No tokens, no codes."""
    policy = tenant_settings.load(session, settings, tenant_id).login_policy
    grants = session.scalars(
        select(McpGrant)
        .where(McpGrant.tenant_id == tenant_id, McpGrant.status == "active")
        .order_by(McpGrant.created_at.desc())
    )
    found = []
    for grant in grants:
        ends = connection_ends(grant, policy)
        if ends > now():
            connection = _connection_json(grant, find_client(session, grant.client_id), ends)
            found.append(_with_person(connection, session.get(User, grant.user_id)))
    return found


def disconnect_any(
    session: Session, settings: Settings, tenant_id: str, connection_id: str, actor: str
) -> dict[str, Any]:
    """End any member's connection in `tenant_id` (the session is bound to it), as `disconnect` does for the
    person's own. Audited `mcp.token_revoke` with the platform owner as actor. NoConnection for an id that is
    not a live connection in this tenant."""
    try:
        grant = session.get(McpGrant, uuid.UUID(connection_id), with_for_update=True)
    except ValueError:
        grant = None
    if grant is None or grant.tenant_id != tenant_id or grant.status != "active":
        raise NoConnection(connection_id)
    revoke_grant(session, grant, actor=actor, reason=DISCONNECTED_BY_OWNER, channel=None)
    session.commit()
    policy = tenant_settings.load(session, settings, tenant_id).login_policy
    ends = connection_ends(grant, policy)
    connection = _connection_json(grant, find_client(session, grant.client_id), ends)
    return _with_person(connection, session.get(User, grant.user_id))


# --- access tokens on /mcp ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class GrantCheck:
    ok: bool
    reason: str = ""
    forbidden: bool = False
    """The tenant's login policy refuses the connection's login (403, not 401: signing in again with another
    login is the way out, the token itself is fine)."""
    grant: McpGrant | None = None


def check_grant(session: Session, settings: Settings, claims: oauth.McpTokenClaims) -> GrantCheck:
    """Whether an access token's grant still stands (the session is bound to the token's tenant): not revoked,
    the token's own, within the connection's lifetime, and its login still allowed by the tenant's login
    policy (TEMPA-067), so a policy change applies at the next request."""
    grant = session.get(McpGrant, claims.grant_id)
    if grant is not None and grant.status == "revoked" and (grant.revoked_reason or "").startswith(SWITCHED):
        return GrantCheck(False, f"this MCP connection {grant.revoked_reason}: renew the token (refresh)")
    if grant is None or grant.status != "active":
        return GrantCheck(False, "this MCP connection was revoked; connect again")
    if grant.client_id != claims.client_id or grant.user_id != claims.user_id:
        return GrantCheck(False, "the token does not match its connection")
    if refused := tenant_settings.login_refusal(
        session, settings, grant.tenant_id, grant.provider, grant.login_mfa
    ):
        return GrantCheck(False, str(refused), forbidden=True, grant=grant)
    policy = tenant_settings.load(session, settings, grant.tenant_id).login_policy
    if connection_ends(grant, policy) <= now():
        return GrantCheck(False, _ended(policy), grant=grant)
    return GrantCheck(True, grant=grant)


# --- switching a connection to another tenant (TEMPA-093) ---------------------------------------------------

SWITCHED = "moved to tenant"
"""The start of a grant's `revoked_reason` when its connection moved to another tenant."""


class SwitchRefused(Exception):
    """The connection cannot move to the tenant asked for: `status` (403, 409) and a message to show."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Switched:
    previous: str
    tenant: str
    grant: McpGrant | None
    """The connection's grant in `tenant`; None when it was there already."""


def consented_tenants(grant: McpGrant) -> list[str]:
    """Where the person allowed the connection to work (#579); a grant from before: its own tenant only."""
    return [str(t) for t in grant.consented_tenants or [grant.tenant_id]]


def _checked_target(session: Session, settings: Settings, grant: McpGrant, target: str) -> User:
    """The person's user in `target` and its login policy, or why the connection cannot go there: not a
    member, not allowed there at the consent (#579), suspended, a login the policy does not allow, or a
    session the policy has ended. Runs in the system context (the session is bound to the connection's own
    tenant)."""
    user = member_in(session, target, user_id=grant.user_id)
    if user is None or user.account_id != grant.account_id:
        raise SwitchRefused(
            403, f"You are not a member of tenant {target}. Ask one of its admins for an invite."
        )
    if target not in consented_tenants(grant):
        raise SwitchRefused(
            403,
            f"You did not allow this connection in {target} when you connected it. Connect again and "
            f"allow {target} on Tempa's consent page, or choose {target} when you sign in.",
        )
    try:
        ensure_active(session, target)
    except TenantInactive as exc:
        raise SwitchRefused(403, str(exc)) from exc
    if refused := tenant_settings.login_refusal(session, settings, target, grant.provider, grant.login_mfa):
        raise SwitchRefused(403, f"{refused} Connect again and sign in to {target} with a login it allows.")
    policy = tenant_settings.load(session, settings, target).login_policy
    if connection_ends(grant, policy) <= now():
        raise SwitchRefused(403, f"{_ended(policy)} Choose {target} when you sign in.")
    return user


def switch_tenant(
    session: Session, settings: Settings, claims: oauth.McpTokenClaims, target: str, actor: str
) -> Switched:
    """Move an MCP connection to another of the person's tenants (TEMPA-093), without a new sign-in, but only
    to one they allowed it in on the consent page (#579); any other needs a new connection and its consent.

    The connection's grant ends in its tenant and a new one, for the same client, account, login and lifetime,
    starts in `target`: the refresh tokens move with it, so the client's next refresh returns a token for
    `target`, and the access token it holds stops at once (its grant is gone). No token ever works in two
    tenants. Checked like a sign-in into `target`: membership, an active tenant, its login policy against the
    connection's login (provider, MFA) and its `session_hours`. Needs `offline_access` (else the client has
    nothing to renew with: it connects again). The session is bound to the connection's tenant."""
    grant = session.get(McpGrant, claims.grant_id, with_for_update=True)
    if grant is None or grant.status != "active":
        raise SwitchRefused(409, "this MCP connection was revoked; connect again")
    if target == grant.tenant_id:
        return Switched(previous=target, tenant=target, grant=None)
    if oauth.SCOPE_OFFLINE not in grant.scope.split():
        raise SwitchRefused(
            409,
            "This connection cannot renew its token (no offline_access): connect again and choose "
            f"{target} when you sign in.",
        )
    previous = grant.tenant_id
    with system_context(session, "mcp oauth: switch a connection's tenant"):
        user = _checked_target(session, settings, grant, target)
        moved = McpGrant(
            tenant_id=target,
            user_id=user.id,
            account_id=grant.account_id,
            client_id=grant.client_id,
            provider=grant.provider,
            login_mfa=grant.login_mfa,
            scope=grant.scope,
            resource=grant.resource,
            status="active",
            code_challenge=grant.code_challenge,
            redirect_uri=grant.redirect_uri,
            code_expires_at=grant.code_expires_at,
            expires_at=grant.expires_at,
            created_at=grant.created_at,  # the sign-in: a login policy's session_hours count from it
            last_used_at=now(),
            consented_tenants=grant.consented_tenants,
        )
        session.add(moved)
        session.flush()
        session.execute(
            update(McpRefreshToken)
            .where(McpRefreshToken.grant_id == grant.id)
            .values(tenant_id=target, grant_id=moved.id)
        )
        audit.record(
            session,
            tenant_id=target,
            actor=actor,
            action=audit.Action.MCP_TENANT_SWITCH,
            target=grant.client_id,
            details={"from": previous, "to": target, "grant": str(moved.id), "previous_grant": str(grant.id)},
        )
    grant.status, grant.revoked_at = "revoked", now()
    grant.revoked_reason = f"{SWITCHED} {target}"
    audit.record(
        session,
        tenant_id=previous,
        actor=actor,
        action=audit.Action.MCP_TENANT_SWITCH,
        target=grant.client_id,
        details={"from": previous, "to": target, "grant": str(moved.id), "previous_grant": str(grant.id)},
    )
    session.commit()
    return Switched(previous=previous, tenant=target, grant=moved)
