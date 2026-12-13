"""Each person signs in to an MCP server themselves (TEMPA-283): tempa-api is the OAuth client and broker.

An endpoint with `auth: per-user` (`mcp/<name>.yaml`) is reached with the person's own access token instead of
a shared credential, so the server shows each developer what they may see there and nothing more.

- **Discovery** (MCP authorization spec): the protected resource metadata of the endpoint's url (RFC 9728),
  then its authorization server's metadata (RFC 8414). PKCE S256 is required; nothing is server-specific.
- **Registration**: once per tenant, authorization server and redirect URI, by dynamic client registration
  (RFC 7591); a confidential client where the server allows one, its secret envelope-encrypted.
- **Connecting**: authorization code with PKCE and `resource` (RFC 8707). The flow is bound to the person who
  started it (the row) and to their browser (the hash of a cookie only that browser holds): the callback
  refuses another browser's state, an expired one and a replay.
- **Tokens**: the refresh token and the current access token are envelope-encrypted with the tenant, the user
  and the endpoint as AAD, never returned, logged or audited. A device session gets the access token only,
  for the person's own device, and only for the origin the server's metadata named. Refreshing rotates the
  refresh token when the server does; a refused refresh marks the connection "needs reconnect".

Pure parts (`resource_metadata_urls`, `read_resource`, `read_server`, `authorize_url`, `client_auth`) do no
I/O; the rest takes the session, the KEK and an `OAuthHttp`.
"""

import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session, undefer

from tempa_api import audit
from tempa_api.auth.oidc import pkce_pair
from tempa_api.auth.principal import Principal
from tempa_api.config import Settings
from tempa_api.db.models import McpConnectState, McpOAuthClient, McpUserConnection, Member, User
from tempa_api.secret_store import KekProvider, Sealed, Undecryptable, aad_for, rewrap, seal, unseal
from tempa_api.services.config import live_model
from tempa_api.services.mcp_sign_in_http import Answer, OAuthHttp, UpstreamError
from tempa_api.services.profiles import NoLiveConfig, effective_for, mcp_endpoint_url
from tempa_api.services.tenant_secrets import origin_of

log = logging.getLogger(__name__)

DEFAULT_SCOPE = "read"
STATE_TTL = timedelta(minutes=10)
REUSE_ACCESS_FOR = timedelta(seconds=120)
"""A stored access token is handed out again while it has at least this long to live; else it is refreshed."""
SESSION_SECONDS = 3600
DEFAULT_ACCESS_SECONDS = 3600
"""An access token whose server named no lifetime: renewed after this, or at its first 401."""
CONNECT_COOKIE = "tempa_connect"
"""The browser binding of a connect flow: a random value whose hash the flow's row holds. Set by tempa-web
(Me, MCP servers) or by tempa-api's device confirmation page; read only at the callback."""
CALLBACK_PATH = "/v1/connections/callback"
CONNECTIONS_PAGE = "/me/servers"
"""tempa-web's page for the person's MCP sign-ins."""
REFUSED_GRANT = ("invalid_grant", "invalid_client", "unauthorized_client", "invalid_scope")
CLIENT_NAME = "Tempa"


class SignInError(Exception):
    """A refused or failed sign-in step; `status` is the HTTP status. Never carries a token."""

    status = 422


class Unavailable(SignInError):
    status = 503


class NotConnected(Exception):
    """The person has no usable sign-in for the endpoint: 428 with where to connect."""

    def __init__(self, endpoint: str, why: str) -> None:
        super().__init__(why)
        self.endpoint = endpoint


def now() -> datetime:
    return datetime.now(UTC)


def binding_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def callback_uri(settings: Settings) -> str:
    return f"{settings.public_url.rstrip('/')}{CALLBACK_PATH}"


def connect_url(settings: Settings, endpoint: str) -> str:
    return f"{settings.web_url.rstrip('/')}{CONNECTIONS_PAGE}?{urlencode({'connect': endpoint})}"


def not_connected_message(settings: Settings, endpoint: str, label: str | None = None) -> str:
    name = label or endpoint
    return (
        f"{name} is not connected for you yet. Open {connect_url(settings, endpoint)} to connect "
        "(one click), "
        "then try again."
    )


# --- pure: metadata ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Resource:
    resource: str
    authorization_server: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class AuthServer:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None
    revocation_endpoint: str | None
    auth_methods: tuple[str, ...]


def _split(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")


def resource_metadata_urls(url: str) -> list[str]:
    """Where the protected resource metadata of `url` is (RFC 9728 3.1): with its path, then at the root."""
    origin, path = _split(url)
    root = f"{origin}/.well-known/oauth-protected-resource"
    return [root + path, root] if path else [root]


def server_metadata_urls(issuer: str) -> list[str]:
    """Where an authorization server's metadata is (RFC 8414 3.1, then OpenID Connect discovery)."""
    origin, path = _split(issuer)
    return [
        f"{origin}/.well-known/oauth-authorization-server{path}",
        f"{origin}/.well-known/openid-configuration{path}",
    ]


def _https(value: Any, what: str) -> str:
    if not isinstance(value, str) or origin_of(value) is None:
        raise SignInError(f"the server's {what} is not an https URL")
    return value


def read_resource(endpoint_url: str, doc: Any) -> Resource:
    """The protected resource metadata, checked: the resource is on the endpoint's origin and names an https
    authorization server."""
    if not isinstance(doc, dict):
        raise SignInError("the MCP server publishes no OAuth protected resource metadata")
    resource = _https(doc.get("resource"), "resource")
    if origin_of(resource) != origin_of(endpoint_url):
        raise SignInError(
            f"the server's metadata is for {origin_of(resource)}, not {origin_of(endpoint_url)}"
        )
    servers = doc.get("authorization_servers")
    if not isinstance(servers, list) or not servers:
        raise SignInError("the MCP server's metadata names no authorization server")
    scopes = doc.get("scopes_supported")
    return Resource(
        resource,
        _https(servers[0], "authorization server"),
        tuple(s for s in scopes if isinstance(s, str)) if isinstance(scopes, list) else (),
    )


def read_server(issuer: str, doc: Any) -> AuthServer:
    """The authorization server metadata, checked: its issuer, https endpoints, the code flow with S256."""
    if not isinstance(doc, dict):
        raise SignInError("the authorization server publishes no metadata")
    if not isinstance(doc.get("issuer"), str) or doc["issuer"].rstrip("/") != issuer.rstrip("/"):
        raise SignInError("the authorization server's metadata names another issuer")
    methods = doc.get("code_challenge_methods_supported")
    if not isinstance(methods, list) or "S256" not in methods:
        raise SignInError("the authorization server does not support PKCE with S256")
    responses = doc.get("response_types_supported")
    if isinstance(responses, list) and "code" not in responses:
        raise SignInError("the authorization server does not support the authorization code flow")
    auth = doc.get("token_endpoint_auth_methods_supported")
    return AuthServer(
        issuer=doc["issuer"],
        authorization_endpoint=_https(doc.get("authorization_endpoint"), "authorization endpoint"),
        token_endpoint=_https(doc.get("token_endpoint"), "token endpoint"),
        registration_endpoint=(
            _https(doc["registration_endpoint"], "registration endpoint")
            if doc.get("registration_endpoint")
            else None
        ),
        revocation_endpoint=(
            _https(doc["revocation_endpoint"], "revocation endpoint")
            if doc.get("revocation_endpoint")
            else None
        ),
        auth_methods=tuple(m for m in auth if isinstance(m, str))
        if isinstance(auth, list)
        else ("client_secret_basic",),
    )


def preferred_auth_method(server: AuthServer) -> str:
    """A confidential client where the server allows one (tempa-api keeps secrets), else a public one."""
    for method in ("client_secret_post", "client_secret_basic", "none"):
        if method in server.auth_methods:
            return method
    raise SignInError("the authorization server allows no client authentication Tempa supports")


def authorize_url(
    server_endpoint: str,
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    state: str,
    challenge: str,
    resource: str,
) -> str:
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": resource,
    }
    separator = "&" if urlsplit(server_endpoint).query else "?"
    return f"{server_endpoint}{separator}{urlencode(query)}"


# --- discovery and registration ---------------------------------------------------------------------------


def _first_json(http: OAuthHttp, urls: list[str]) -> Any:
    for url in urls:
        answer = http.get(url)
        if answer.status == 200 and isinstance(answer.body, dict):
            return answer.body
    return None


def discover(http: OAuthHttp, endpoint_url: str) -> tuple[Resource, AuthServer]:
    try:
        resource = read_resource(endpoint_url, _first_json(http, resource_metadata_urls(endpoint_url)))
        issuer = resource.authorization_server
        return resource, read_server(issuer, _first_json(http, server_metadata_urls(issuer)))
    except UpstreamError as exc:
        raise Unavailable(f"cannot read the server's sign-in metadata: {exc}") from None


def _client_aad(issuer: str, redirect_uri: str) -> str:
    return f"mcp_oauth_client:{issuer}:{redirect_uri}"


def client_for(
    session: Session, kek: KekProvider, http: OAuthHttp, tenant_id: str, server: AuthServer, redirect_uri: str
) -> McpOAuthClient:
    """The tenant's registration at `server`, registering on first use (serialised per tenant and server, so
    two first connects do not register twice)."""
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('mcp_oauth_client'), hashtext(:k))"),
        {"k": f"{tenant_id} {server.issuer}"},
    )
    found = session.scalar(
        select(McpOAuthClient).where(
            McpOAuthClient.tenant_id == tenant_id,
            McpOAuthClient.issuer == server.issuer,
            McpOAuthClient.redirect_uri == redirect_uri,
        )
    )
    if found is not None:
        return found
    if server.registration_endpoint is None:
        raise SignInError(
            "the authorization server has no dynamic client registration; Tempa cannot register itself there"
        )
    method = preferred_auth_method(server)
    try:
        answer = http.post(
            server.registration_endpoint,
            json_body={
                "client_name": CLIENT_NAME,
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": method,
            },
        )
    except UpstreamError as exc:
        raise Unavailable(f"cannot register Tempa at the authorization server: {exc}") from None
    body = answer.body if isinstance(answer.body, dict) else {}
    if answer.status not in (200, 201) or not isinstance(body.get("client_id"), str):
        raise SignInError(f"the authorization server refused Tempa's registration (HTTP {answer.status})")
    secret = body.get("client_secret") if isinstance(body.get("client_secret"), str) else None
    granted = body.get("token_endpoint_auth_method")
    method = granted if isinstance(granted, str) and granted in ("none", *SECRET_METHODS) else method
    if secret is None:
        method = "none"
    client = McpOAuthClient(
        tenant_id=tenant_id,
        issuer=server.issuer,
        redirect_uri=redirect_uri,
        client_id=body["client_id"],
        auth_method=method,
    )
    if secret is not None:
        sealed = seal(kek, secret.encode(), aad_for(tenant_id, _client_aad(server.issuer, redirect_uri)))
        client.secret_ciphertext, client.secret_wrapped_key, client.kek_id = (
            sealed.ciphertext,
            sealed.wrapped_key,
            sealed.kek_id,
        )
    session.add(client)
    session.flush()
    return client


SECRET_METHODS = ("client_secret_post", "client_secret_basic")


def client_auth(
    session: Session, kek: KekProvider, client: McpOAuthClient
) -> tuple[dict[str, str], tuple[str, str] | None]:
    """The form fields and the basic credentials that authenticate `client` at the token endpoint."""
    if client.auth_method not in SECRET_METHODS:
        return {"client_id": client.client_id}, None
    row = session.scalar(
        select(McpOAuthClient)
        .options(undefer(McpOAuthClient.secret_ciphertext), undefer(McpOAuthClient.secret_wrapped_key))
        .where(McpOAuthClient.id == client.id)
    )
    if row is None or row.secret_ciphertext is None or row.secret_wrapped_key is None or row.kek_id is None:
        raise SignInError("Tempa's client secret at the authorization server is missing")
    secret = unseal(
        kek,
        Sealed(row.secret_ciphertext, row.secret_wrapped_key, row.kek_id),
        aad_for(client.tenant_id, _client_aad(client.issuer, client.redirect_uri)),
    ).decode()
    if client.auth_method == "client_secret_basic":
        return {}, (client.client_id, secret)
    return {"client_id": client.client_id, "client_secret": secret}, None


# --- which endpoints are per-user -------------------------------------------------------------------------


@dataclass(frozen=True)
class PerUser:
    name: str
    description: str | None
    url: str
    scope: str


def per_user_endpoints(session: Session, settings: Settings, tenant_id: str) -> dict[str, PerUser]:
    """The live config's `auth: per-user` endpoints, with the url they have now (`mcp_urls` applied)."""
    live = live_model(session, tenant_id)
    if live is None:
        return {}
    found: dict[str, PerUser] = {}
    for name, endpoint in live[1].mcp.items():
        if endpoint.auth != "per-user":
            continue
        url = mcp_endpoint_url(session, settings, tenant_id, name) or endpoint.url
        found[name] = PerUser(name, endpoint.description, url, endpoint.scope or DEFAULT_SCOPE)
    return found


def in_profile(session: Session, settings: Settings, principal: Principal) -> list[str]:
    """The per-user endpoints of the person's own profile (their default team, no repo), in profile order."""
    try:
        effective = effective_for(session, settings, principal, None, "claude-code", now())
    except (NoLiveConfig, LookupError):
        return []
    return [m.name for m in effective.profile.mcp if m.auth == "per-user"]


def connected_names(session: Session, tenant_id: str, user_id: uuid.UUID) -> set[str]:
    return set(
        session.scalars(
            select(McpUserConnection.endpoint).where(
                McpUserConnection.tenant_id == tenant_id,
                McpUserConnection.user_id == user_id,
                McpUserConnection.status == "connected",
            )
        )
    )


def missing(session: Session, settings: Settings, principal: Principal) -> list[PerUser]:
    """The per-user endpoints of the person's profile they have no working sign-in for."""
    endpoints = per_user_endpoints(session, settings, principal.tenant_id)
    have = connected_names(session, principal.tenant_id, principal.user_id)
    return [
        endpoints[n] for n in in_profile(session, settings, principal) if n in endpoints and n not in have
    ]


# --- connecting -------------------------------------------------------------------------------------------


def start(
    session: Session,
    kek: KekProvider | None,
    http: OAuthHttp,
    settings: Settings,
    principal: Principal,
    endpoint: str,
    binding: str,
    flow: str,
) -> str:
    """Begin connecting `endpoint` for the person, bound to the browser whose cookie hashes to `binding`.
    Returns the authorization server's URL to send the browser to. Not committed."""
    if kek is None:
        raise Unavailable("the secret store is not configured on this installation (TEMPA_SECRETS_KEK)")
    target = per_user_endpoints(session, settings, principal.tenant_id).get(endpoint)
    if target is None:
        raise SignInError(
            f"'{endpoint}' is not an MCP endpoint people sign in to themselves (auth: per-user)"
        )
    resource, server = discover(http, target.url)
    redirect = callback_uri(settings)
    client = client_for(session, kek, http, principal.tenant_id, server, redirect)
    state = secrets.token_urlsafe(32)
    verifier, challenge = pkce_pair()
    purge_states(session)
    session.add(
        McpConnectState(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            endpoint=endpoint,
            state_hash=binding_hash(state),
            binding_hash=binding,
            code_verifier=verifier,
            client_ref=client.id,
            resource=resource.resource,
            issuer=server.issuer,
            token_endpoint=server.token_endpoint,
            revocation_endpoint=server.revocation_endpoint,
            scope=target.scope,
            flow=flow,
            expires_at=now() + STATE_TTL,
        )
    )
    session.flush()
    return authorize_url(
        server.authorization_endpoint,
        client_id=client.client_id,
        redirect_uri=redirect,
        scope=target.scope,
        state=state,
        challenge=challenge,
        resource=resource.resource,
    )


def pending(session: Session, state: str) -> McpConnectState | None:
    """The connect flow of `state` (any tenant: the callback has no signed-in caller; system context)."""
    if not state:
        return None
    return session.scalar(select(McpConnectState).where(McpConnectState.state_hash == binding_hash(state)))


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str | None
    expires_at: datetime
    scope: str | None


def _tokens(answer_body: Any, fallback_scope: str | None) -> Tokens:
    body = answer_body if isinstance(answer_body, dict) else {}
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise SignInError("the authorization server returned no access token")
    kind = body.get("token_type")
    if isinstance(kind, str) and kind.lower() != "bearer":
        raise SignInError("the authorization server returned a token Tempa cannot use (not a bearer token)")
    lifetime = body.get("expires_in")
    seconds = int(lifetime) if isinstance(lifetime, int | float) and lifetime > 0 else DEFAULT_ACCESS_SECONDS
    refresh = body.get("refresh_token")
    scope = body.get("scope")
    return Tokens(
        access,
        refresh if isinstance(refresh, str) and refresh else None,
        now() + timedelta(seconds=seconds),
        scope if isinstance(scope, str) else fallback_scope,
    )


def _token_request(
    session: Session,
    kek: KekProvider,
    http: OAuthHttp,
    client: McpOAuthClient,
    url: str,
    form: dict[str, str],
) -> Answer:
    fields, basic = client_auth(session, kek, client)
    return http.post(url, form=form | fields, basic=basic)


def _aad(tenant_id: str, user_id: uuid.UUID, endpoint: str, kind: str) -> bytes:
    return aad_for(tenant_id, f"mcp_sign_in:{user_id}:{endpoint}:{kind}")


def _store(kek: KekProvider, row: McpUserConnection, tokens: Tokens, refresh: str | None) -> None:
    """Seal both tokens under the active KEK (the refresh token kept when the server did not rotate it)."""
    access = seal(kek, tokens.access.encode(), _aad(row.tenant_id, row.user_id, row.endpoint, "access"))
    row.access_ciphertext, row.access_wrapped_key = access.ciphertext, access.wrapped_key
    row.refresh_ciphertext = row.refresh_wrapped_key = None
    if refresh is not None:
        sealed = seal(kek, refresh.encode(), _aad(row.tenant_id, row.user_id, row.endpoint, "refresh"))
        row.refresh_ciphertext, row.refresh_wrapped_key = sealed.ciphertext, sealed.wrapped_key
    row.kek_id = access.kek_id
    row.access_expires_at = tokens.expires_at


def finish(
    session: Session, kek: KekProvider | None, http: OAuthHttp, flow: McpConnectState, code: str
) -> McpUserConnection:
    """Redeem the code of a checked connect flow (`flow` marked used by the caller) and keep the person's
    tokens. Replaces an earlier connection of theirs to the endpoint. Not committed."""
    if kek is None:
        raise Unavailable("the secret store is not configured on this installation (TEMPA_SECRETS_KEK)")
    client = session.get(McpOAuthClient, flow.client_ref)
    if client is None:
        raise SignInError("Tempa's registration at the authorization server is gone; connect again")
    try:
        answer = _token_request(
            session,
            kek,
            http,
            client,
            flow.token_endpoint,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": client.redirect_uri,
                "code_verifier": flow.code_verifier,
                "resource": flow.resource,
            },
        )
    except UpstreamError as exc:
        raise Unavailable(f"cannot reach the authorization server: {exc}") from None
    if answer.status != 200:
        raise SignInError(f"the authorization server did not accept the sign-in (HTTP {answer.status})")
    tokens = _tokens(answer.body, flow.scope)
    origin = origin_of(flow.resource)
    if origin is None:  # read_resource checked it; never store a token without its origin
        raise SignInError("the server's resource is not an https URL")
    row = session.scalar(
        select(McpUserConnection).where(
            McpUserConnection.tenant_id == flow.tenant_id,
            McpUserConnection.user_id == flow.user_id,
            McpUserConnection.endpoint == flow.endpoint,
        )
    )
    if row is None:
        row = McpUserConnection(tenant_id=flow.tenant_id, user_id=flow.user_id, endpoint=flow.endpoint)
        session.add(row)
    row.status, row.resource, row.origin, row.issuer = "connected", flow.resource, origin, flow.issuer
    row.client_ref, row.token_endpoint, row.revocation_endpoint = (
        client.id,
        flow.token_endpoint,
        flow.revocation_endpoint,
    )
    row.scope, row.connected_at, row.refreshed_at, row.failed_at = tokens.scope, now(), None, None
    _store(kek, row, tokens, tokens.refresh)
    session.flush()
    user = session.get(User, flow.user_id)
    audit.record(
        session,
        tenant_id=flow.tenant_id,
        actor=user.email if user else str(flow.user_id),
        action=audit.Action.MCP_SIGN_IN_CONNECT,
        target=flow.endpoint,
        channel="web",
        details={"endpoint": flow.endpoint, "origin": origin, "scope": tokens.scope, "flow": flow.flow},
    )
    return row


# --- using it ---------------------------------------------------------------------------------------------


def _locked(session: Session, tenant_id: str, user_id: uuid.UUID, endpoint: str) -> McpUserConnection | None:
    return session.scalar(
        select(McpUserConnection)
        .options(
            undefer(McpUserConnection.refresh_ciphertext),
            undefer(McpUserConnection.refresh_wrapped_key),
            undefer(McpUserConnection.access_ciphertext),
            undefer(McpUserConnection.access_wrapped_key),
        )
        .where(
            McpUserConnection.tenant_id == tenant_id,
            McpUserConnection.user_id == user_id,
            McpUserConnection.endpoint == endpoint,
        )
        .with_for_update()
    )


def _reveal(kek: KekProvider, row: McpUserConnection, kind: str) -> str | None:
    cipher, wrapped = (
        (row.access_ciphertext, row.access_wrapped_key)
        if kind == "access"
        else (row.refresh_ciphertext, row.refresh_wrapped_key)
    )
    if cipher is None or wrapped is None:
        return None
    try:
        return unseal(
            kek, Sealed(cipher, wrapped, row.kek_id), _aad(row.tenant_id, row.user_id, row.endpoint, kind)
        ).decode()
    except Undecryptable as exc:
        log.error("tenant %s: an MCP sign-in for %s does not decrypt (%s)", row.tenant_id, row.endpoint, exc)
        return None


def _needs_reconnect(session: Session, row: McpUserConnection, why: str, actor: str) -> None:
    row.status, row.failed_at = "needs_reconnect", now()
    row.access_ciphertext = row.access_wrapped_key = None
    row.access_expires_at = None
    audit.record(
        session,
        tenant_id=row.tenant_id,
        actor=actor,
        action=audit.Action.MCP_SIGN_IN_REFRESH_FAILED,
        target=row.endpoint,
        details={"endpoint": row.endpoint, "origin": row.origin, "reason": why},
    )
    session.commit()


def access_token(
    session: Session,
    kek: KekProvider | None,
    http: OAuthHttp,
    principal: Principal,
    endpoint: str,
    url: str,
    *,
    force: bool = False,
) -> tuple[str, int]:
    """The person's access token for `endpoint` at `url` and how long the device may keep it (seconds).
    NotConnected without a working sign-in; Unavailable when the server cannot be reached. Commits."""
    row = _locked(session, principal.tenant_id, principal.user_id, endpoint) if kek is not None else None
    if row is None or kek is None or row.status != "connected":
        session.rollback()
        raise NotConnected(endpoint, "not connected")
    if origin_of(url) != row.origin:
        # The endpoint moved to another server: its token is never sent there (as TEMPA-220).
        session.rollback()
        raise NotConnected(endpoint, "the endpoint's url changed; connect again")
    current = now()
    if (
        not force
        and row.access_expires_at is not None
        and row.access_expires_at - current >= REUSE_ACCESS_FOR
    ):
        token = _reveal(kek, row, "access")
        if token is not None:
            return _used(session, row, token, current)
    refresh = _reveal(kek, row, "refresh")
    if refresh is None:
        _needs_reconnect(session, row, "no refresh token", principal.actor)
        raise NotConnected(endpoint, "the sign-in expired")
    client = session.get(McpOAuthClient, row.client_ref)
    if client is None:
        _needs_reconnect(session, row, "client registration gone", principal.actor)
        raise NotConnected(endpoint, "the sign-in expired")
    try:
        answer = _token_request(
            session,
            kek,
            http,
            client,
            row.token_endpoint,
            {"grant_type": "refresh_token", "refresh_token": refresh, "resource": row.resource},
        )
    except UpstreamError as exc:
        session.rollback()
        raise Unavailable(f"cannot reach the authorization server of '{endpoint}': {exc}") from None
    error = answer.body.get("error") if isinstance(answer.body, dict) else None
    if answer.status in (400, 401) and (error in REFUSED_GRANT or error is None):
        _needs_reconnect(session, row, str(error or f"HTTP {answer.status}"), principal.actor)
        raise NotConnected(endpoint, "the server refused the sign-in; connect again")
    if answer.status != 200:
        session.rollback()
        raise Unavailable(f"the authorization server of '{endpoint}' answered HTTP {answer.status}")
    try:
        tokens = _tokens(answer.body, row.scope)
    except SignInError as exc:
        session.rollback()
        raise Unavailable(str(exc)) from None
    _store(kek, row, tokens, tokens.refresh or refresh)
    row.refreshed_at = current
    if tokens.scope:
        row.scope = tokens.scope
    return _used(session, row, tokens.access, current)


def _used(session: Session, row: McpUserConnection, token: str, current: datetime) -> tuple[str, int]:
    row.last_used_at = current
    ends = row.access_expires_at or current
    remaining = int((ends - current).total_seconds()) - 30
    session.commit()
    return token, max(60, min(SESSION_SECONDS, remaining))


# --- listing, disconnecting, offboarding ------------------------------------------------------------------


def connection_json(row: McpUserConnection | None, endpoint: PerUser | None, name: str) -> dict[str, Any]:
    status = row.status if row is not None else "not_connected"
    return {
        "endpoint": name,
        "description": endpoint.description if endpoint else None,
        "origin": origin_of(endpoint.url) if endpoint else (row.origin if row else None),
        "status": status,
        "connected_at": row.connected_at.isoformat() if row and row.connected_at else None,
        "last_used_at": row.last_used_at.isoformat() if row and row.last_used_at else None,
        "failed_at": row.failed_at.isoformat() if row and row.failed_at else None,
        "scope": row.scope if row else None,
        "in_profile": False,
    }


def connections_of(session: Session, settings: Settings, principal: Principal) -> list[dict[str, Any]]:
    """The per-user endpoints of the person's profile and every sign-in they have, with its status."""
    endpoints = per_user_endpoints(session, settings, principal.tenant_id)
    profile = [n for n in in_profile(session, settings, principal) if n in endpoints]
    rows = {
        r.endpoint: r
        for r in session.scalars(
            select(McpUserConnection).where(
                McpUserConnection.tenant_id == principal.tenant_id,
                McpUserConnection.user_id == principal.user_id,
            )
        )
    }
    names = profile + sorted(n for n in rows if n not in profile)
    out = []
    for name in names:
        item = connection_json(rows.get(name), endpoints.get(name), name)
        item["in_profile"] = name in profile
        item["connect_url"] = connect_url(settings, name) if name in endpoints else None
        out.append(item)
    return out


def _revoke_remote(
    session: Session, kek: KekProvider | None, http: OAuthHttp | None, row: McpUserConnection
) -> bool:
    """Ask the server to revoke the refresh token (RFC 7009), best effort. Whether it said yes."""
    if kek is None or http is None or row.revocation_endpoint is None:
        return False
    full = _locked(session, row.tenant_id, row.user_id, row.endpoint)
    client = session.get(McpOAuthClient, row.client_ref)
    token = _reveal(kek, full, "refresh") if full is not None else None
    if token is None or client is None:
        return False
    try:
        answer = _token_request(
            session,
            kek,
            http,
            client,
            row.revocation_endpoint,
            {"token": token, "token_type_hint": "refresh_token"},
        )
    except (UpstreamError, SignInError, Undecryptable):
        return False
    return answer.status == 200


def disconnect(
    session: Session,
    kek: KekProvider | None,
    http: OAuthHttp | None,
    tenant_id: str,
    user_id: uuid.UUID,
    endpoint: str,
    actor: str,
    reason: str,
) -> bool:
    """End the person's sign-in to `endpoint`: revoked at the server when it offers that, then deleted and
    audited. False when there was none. Not committed."""
    row = session.scalar(
        select(McpUserConnection).where(
            McpUserConnection.tenant_id == tenant_id,
            McpUserConnection.user_id == user_id,
            McpUserConnection.endpoint == endpoint,
        )
    )
    if row is None:
        return False
    revoked = _revoke_remote(session, kek, http, row)
    session.delete(row)
    session.flush()
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.MCP_SIGN_IN_DISCONNECT,
        target=endpoint,
        details={"endpoint": endpoint, "origin": row.origin, "reason": reason, "revoked_at_server": revoked},
    )
    return True


def forget_if_left(
    session: Session, kek: KekProvider | None, http: OAuthHttp | None, user: User, actor: str
) -> int:
    """After a role was taken away: when the person has no role left in the tenant, end all their sign-ins
    (they left). Returns how many. Not committed."""
    if session.scalar(select(func.count()).select_from(Member).where(Member.user_id == user.id)):
        return 0
    names = list(
        session.scalars(
            select(McpUserConnection.endpoint).where(
                McpUserConnection.tenant_id == user.tenant_id, McpUserConnection.user_id == user.id
            )
        )
    )
    for name in names:
        disconnect(session, kek, http, user.tenant_id, user.id, name, actor, f"{user.email} left the tenant")
    session.execute(delete(McpConnectState).where(McpConnectState.user_id == user.id))
    return len(names)


def counts(session: Session, tenant_id: str) -> dict[str, dict[str, int]]:
    """Per endpoint, how many people are connected and how many need to reconnect (counts only)."""
    rows = session.execute(
        select(McpUserConnection.endpoint, McpUserConnection.status, func.count())
        .where(McpUserConnection.tenant_id == tenant_id)
        .group_by(McpUserConnection.endpoint, McpUserConnection.status)
    ).all()
    out: dict[str, dict[str, int]] = {}
    for endpoint, status, count in rows:
        out.setdefault(endpoint, {"connected": 0, "needs_reconnect": 0})[status] = int(count)
    return out


def purge_states(session: Session) -> None:
    """Connect flows that ended (used or expired a day ago). Not committed."""
    session.execute(delete(McpConnectState).where(McpConnectState.expires_at < now() - timedelta(days=1)))


def _rewrapped(kek: KekProvider, wrapped: bytes, kek_id: str, aad: bytes) -> bytes:
    return rewrap(kek, Sealed(b"", wrapped, kek_id), aad).wrapped_key


def rewrap_all(session: Session, kek: KekProvider) -> tuple[int, int]:
    """After a KEK rotation (`python -m tempa_api.secret_store rewrap`): re-wrap the data keys of every
    sign-in and client secret not under the active KEK. Returns (re-wrapped, failed). Not committed."""
    done = failed = 0
    rows = session.scalars(
        select(McpUserConnection)
        .options(
            undefer(McpUserConnection.refresh_wrapped_key), undefer(McpUserConnection.access_wrapped_key)
        )
        .where(McpUserConnection.kek_id != kek.active_id)
    )
    for row in rows:
        try:
            if row.refresh_wrapped_key is not None:
                aad = _aad(row.tenant_id, row.user_id, row.endpoint, "refresh")
                row.refresh_wrapped_key = _rewrapped(kek, row.refresh_wrapped_key, row.kek_id, aad)
            if row.access_wrapped_key is not None:
                aad = _aad(row.tenant_id, row.user_id, row.endpoint, "access")
                row.access_wrapped_key = _rewrapped(kek, row.access_wrapped_key, row.kek_id, aad)
        except Undecryptable as exc:
            log.error(
                "tenant %s: a sign-in to %s cannot be re-wrapped (%s)", row.tenant_id, row.endpoint, exc
            )
            failed += 1
            continue
        row.kek_id = kek.active_id
        done += 1
    clients = session.scalars(
        select(McpOAuthClient)
        .options(undefer(McpOAuthClient.secret_wrapped_key))
        .where(McpOAuthClient.kek_id.is_not(None), McpOAuthClient.kek_id != kek.active_id)
    )
    for client in clients:
        if client.secret_wrapped_key is None or client.kek_id is None:
            continue
        aad = aad_for(client.tenant_id, _client_aad(client.issuer, client.redirect_uri))
        try:
            client.secret_wrapped_key = _rewrapped(kek, client.secret_wrapped_key, client.kek_id, aad)
        except Undecryptable as exc:
            log.error(
                "tenant %s: an MCP client registration cannot be re-wrapped (%s)", client.tenant_id, exc
            )
            failed += 1
            continue
        client.kek_id = kek.active_id
        done += 1
    session.flush()
    return done, failed
