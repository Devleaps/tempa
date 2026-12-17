"""OAuth for the Tempa MCP server (TEMPA-092): the pure parts, free of I/O.

tempa-api is the authorisation server for its own MCP endpoint (`/mcp`), per the MCP authorization spec. This
module holds what needs no database: the resource and its metadata URLs, the scopes, the redirect URI rules of
dynamic client registration, PKCE, the signed authorization request carried through the sign-in, and the
access token.

**Access token**: HS256 with `TEMPA_TOKEN_SECRET` like every Tempa-issued token, issuer = the public URL,
`typ: mcp` and audience = the resource, `<TEMPA_PUBLIC_URL>/mcp` (RFC 8707): a token for the MCP server only.
Claims `sub` (user), `tid` (tenant), `acc` (account), `cid` (client id), `gid` (the grant, the row that makes
the token revocable), `scope`. `TEMPA_MCP_ACCESS_TOKEN_TTL_SECONDS` (1 h). A device, user or Entra token is
never accepted as one, nor the other way round.
"""

import base64
import hashlib
import hmac
import ipaddress
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urlsplit

import jwt

from tempa_api.config import Settings

ACCESS_TYPE = "mcp"
REQUEST_TYPE = "mcp_request"
REQUEST_AUDIENCE = "tempa-mcp-authorize"
REQUEST_TTL_SECONDS = 15 * 60
"""The authorization request rides along the sign-in (provider round trip, e-mail link, tenant choice)."""
CODE_TTL_SECONDS = 120
"""An authorization code is redeemed by the client right after the redirect."""

SCOPE_MCP = "mcp"
SCOPE_OFFLINE = "offline_access"
SCOPES = (SCOPE_MCP, SCOPE_OFFLINE)
SCOPE_DESCRIPTIONS = {
    SCOPE_MCP: "use the Tempa MCP tools as you, with your roles, in this organisation",
    SCOPE_OFFLINE: "stay connected without signing in again (until you disconnect it, at most {days} days)",
}
MAX_REDIRECT_URIS = 10
MAX_CLIENT_NAME = 100
LOOPBACK_HOSTS = ("localhost",)

AUTHORIZE_PATH = "/v1/oauth/authorize"
TOKEN_PATH = "/v1/oauth/token"
REGISTER_PATH = "/v1/oauth/register"
REVOKE_PATH = "/v1/oauth/revoke"
RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"


class InvalidMcpToken(Exception):
    pass


def base_url(settings: Settings) -> str:
    return settings.public_url.rstrip("/")


def issuer(settings: Settings) -> str:
    """The authorisation server's issuer (RFC 8414): the public URL, no path, as in every Tempa token."""
    return base_url(settings)


def resource(settings: Settings) -> str:
    """The protected resource (RFC 8707, RFC 9728): the MCP endpoint's canonical URL."""
    return f"{base_url(settings)}/mcp"


def resource_metadata_url(settings: Settings) -> str:
    """RFC 9728 §3.1: the well-known path inserted before the resource's path."""
    return f"{base_url(settings)}{RESOURCE_METADATA_PATH}/mcp"


def challenge(settings: Settings, error: str | None = None, description: str | None = None) -> str:
    """The `WWW-Authenticate` value of a 401 from `/mcp` (RFC 6750 §3, RFC 9728 §5.1). Without a token there
    is no error code; with a bad one `invalid_token`."""
    parts = [f'resource_metadata="{resource_metadata_url(settings)}"', f'scope="{" ".join(SCOPES)}"']
    if error:
        parts.append(f'error="{error}"')
        if description:
            parts.append(f'error_description="{_quoted(description)}"')
    return "Bearer " + ", ".join(parts)


def _quoted(value: str) -> str:
    return "".join(c for c in value if c.isprintable() and c not in '"\\')[:200]


def same_resource(settings: Settings, value: str) -> bool:
    """Whether a `resource` parameter names the MCP endpoint (a trailing slash is the same resource)."""
    return value.rstrip("/") == resource(settings)


# --- scopes -------------------------------------------------------------------------------------------------


class InvalidScope(ValueError):
    pass


def parse_scope(value: str | None) -> tuple[str, ...]:
    """The scopes asked for, in Tempa's order; none asked: every scope. `mcp` is always granted (the only
    thing to use the token for); an unknown scope is refused (`invalid_scope`)."""
    asked = set((value or "").split())
    if not asked:
        return SCOPES
    unknown = asked - set(SCOPES)
    if unknown:
        raise InvalidScope(f"unknown scope: {' '.join(sorted(unknown))}")
    return tuple(s for s in SCOPES if s in asked | {SCOPE_MCP})


def narrowed(granted: str, asked: str | None) -> str:
    """A refresh may ask for fewer scopes than the grant holds, never more (RFC 6749 §6)."""
    have = granted.split()
    if not asked:
        return granted
    wanted = asked.split()
    if not set(wanted) <= set(have):
        raise InvalidScope("a refresh cannot add scopes")
    return " ".join(s for s in have if s in wanted or s == SCOPE_MCP)


# --- redirect URIs (dynamic client registration, RFC 7591; native apps, RFC 8252) ---------------------------


class InvalidRedirectUri(ValueError):
    pass


def _loopback(host: str) -> bool:
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _split(value: str) -> SplitResult | None:
    """The parts of a URL, or None when it is not one (a port that is not a number counts)."""
    try:
        parts = urlsplit(value)
        if parts.port is not None and parts.port == 0:
            return None
    except ValueError:
        return None
    return parts


def check_redirect_uri(value: str) -> str:
    """A redirect URI a client may register: `https` with a host, or `http` to a loopback address (a CLI's
    local listener, RFC 8252 §7.3). No fragment, no user info, nothing else: no custom schemes, no plain
    `http` to another host. Returned as given (matching is exact)."""
    if not isinstance(value, str) or not value or len(value) > 2000 or value != value.strip():
        raise InvalidRedirectUri("a redirect URI must be a non-empty URL")
    parts = _split(value)
    if parts is None:
        raise InvalidRedirectUri(f"{value} is not a URL")
    host = (parts.hostname or "").lower()
    if parts.fragment or "#" in value:
        raise InvalidRedirectUri(f"{value}: a redirect URI has no fragment")
    if parts.username is not None or parts.password is not None:
        raise InvalidRedirectUri(f"{value}: a redirect URI has no user info")
    if not host:
        raise InvalidRedirectUri(f"{value}: a redirect URI needs a host")
    if parts.scheme == "https" or (parts.scheme == "http" and _loopback(host)):
        return value
    raise InvalidRedirectUri(
        f"{value}: only https, or http to a loopback address (localhost, 127.0.0.1, [::1])"
    )


def redirect_matches(registered: list[str], value: str) -> bool:
    """Exact match against a registered URI. The one allowance is RFC 8252 §7.3: for a loopback `http` URI the
    port may differ (a native client listens on whatever port is free); scheme, host, path and query must
    still be identical."""
    if value in registered:
        return True
    asked = _split(value)
    if asked is None or asked.scheme != "http" or not _loopback((asked.hostname or "").lower()):
        return False
    for uri in registered:
        known = urlsplit(uri)
        if (
            known.scheme == "http"
            and (known.hostname or "").lower() == (asked.hostname or "").lower()
            and known.path == asked.path
            and known.query == asked.query
            and not asked.fragment
        ):
            return True
    return False


def redirect_host(uri: str) -> str:
    """What the consent page shows of where the browser goes back to: the host, and the port for loopback."""
    parts = urlsplit(uri)
    return parts.netloc.lower()


def client_name(value: Any) -> str:
    """The name a client registered under, printable and short; it is shown as the client's own claim."""
    if not isinstance(value, str):
        return "MCP client"
    cleaned = " ".join("".join(c for c in value if c.isprintable()).split())[:MAX_CLIENT_NAME]
    return cleaned or "MCP client"


# --- PKCE (RFC 7636) ----------------------------------------------------------------------------------------


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def pkce_matches(challenge_value: str, verifier: str | None) -> bool:
    """The verifier (43 to 128 unreserved characters) hashes to the challenge (S256 only)."""
    if not verifier or not 43 <= len(verifier) <= 128:
        return False
    if any(not (c.isascii() and (c.isalnum() or c in "-._~")) for c in verifier):
        return False
    return hmac.compare_digest(s256(verifier), challenge_value)


def valid_challenge(value: str | None) -> bool:
    """An S256 challenge: 43 base64url characters."""
    return bool(value) and len(value or "") == 43 and all(c.isalnum() or c in "-_" for c in value or "")


# --- the authorization request, signed, through the sign-in -------------------------------------------------


@dataclass(frozen=True)
class AuthorizationRequest:
    client_id: str
    redirect_uri: str
    code_challenge: str
    state: str | None
    scope: str
    resource: str


def _secret(settings: Settings) -> str:
    if not settings.token_secret:
        raise InvalidMcpToken("TEMPA_TOKEN_SECRET is not configured")
    return settings.token_secret


def encode_request(settings: Settings, request: AuthorizationRequest) -> str:
    """The validated authorization request, signed: it goes along the sign-in as a query parameter and in the
    sign-in cookie, so nothing about it can be changed on the way."""
    now = int(time.time())
    body = {
        "iss": issuer(settings),
        "aud": REQUEST_AUDIENCE,
        "typ": REQUEST_TYPE,
        "iat": now,
        "exp": now + REQUEST_TTL_SECONDS,
        "r": {
            "client_id": request.client_id,
            "redirect_uri": request.redirect_uri,
            "code_challenge": request.code_challenge,
            "state": request.state,
            "scope": request.scope,
            "resource": request.resource,
        },
    }
    return jwt.encode(body, _secret(settings), algorithm="HS256")


def decode_request(settings: Settings, value: str) -> AuthorizationRequest:
    try:
        claims: dict[str, Any] = jwt.decode(
            value,
            _secret(settings),
            algorithms=["HS256"],
            audience=REQUEST_AUDIENCE,
            issuer=issuer(settings),
            options={"require": ["exp", "typ", "r"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidMcpToken(str(exc)) from exc
    raw = claims.get("r")
    if claims.get("typ") != REQUEST_TYPE or not isinstance(raw, dict):
        raise InvalidMcpToken("not an MCP authorization request")
    try:
        return AuthorizationRequest(
            client_id=str(raw["client_id"]),
            redirect_uri=str(raw["redirect_uri"]),
            code_challenge=str(raw["code_challenge"]),
            state=None if raw.get("state") is None else str(raw["state"]),
            scope=str(raw["scope"]),
            resource=str(raw["resource"]),
        )
    except KeyError as exc:
        raise InvalidMcpToken("malformed MCP authorization request") from exc


# --- the access token ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class McpTokenClaims:
    user_id: uuid.UUID
    tenant_id: str
    account_id: uuid.UUID
    client_id: str
    grant_id: uuid.UUID
    scope: str
    expires_at: int


def issue_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    tenant_id: str,
    account_id: uuid.UUID,
    client_id: str,
    grant_id: uuid.UUID,
    scope: str,
    ttl: int | None = None,
) -> tuple[str, int]:
    """An access token for the MCP resource, and its lifetime in seconds
    (`TEMPA_MCP_ACCESS_TOKEN_TTL_SECONDS`, or `ttl` when the connection ends sooner)."""
    now = int(time.time())
    ttl = settings.mcp_access_token_ttl_seconds if ttl is None else ttl
    body = {
        "iss": issuer(settings),
        "aud": resource(settings),
        "typ": ACCESS_TYPE,
        "iat": now,
        "exp": now + ttl,
        "sub": str(user_id),
        "tid": tenant_id,
        "acc": str(account_id),
        "cid": client_id,
        "gid": str(grant_id),
        "scope": scope,
    }
    return jwt.encode(body, _secret(settings), algorithm="HS256"), ttl


def is_mcp_token(settings: Settings, token: str) -> bool:
    """Whether a bearer token claims to be a Tempa MCP access token (unverified: `verify_access_token` checks
    it)."""
    try:
        claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return False
    return bool(claims.get("iss") == issuer(settings) and claims.get("typ") == ACCESS_TYPE)


def verify_access_token(settings: Settings, token: str) -> McpTokenClaims:
    """Signature, issuer, expiry, `typ` and the audience: this installation's `/mcp` and nothing else."""
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            _secret(settings),
            algorithms=["HS256"],
            audience=resource(settings),
            issuer=issuer(settings),
            options={"require": ["exp", "typ", "sub", "tid", "acc", "cid", "gid", "scope"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidMcpToken(str(exc)) from exc
    if claims.get("typ") != ACCESS_TYPE:
        raise InvalidMcpToken("not an MCP access token")
    if SCOPE_MCP not in str(claims["scope"]).split():
        raise InvalidMcpToken("the token lacks the mcp scope")
    try:
        return McpTokenClaims(
            user_id=uuid.UUID(str(claims["sub"])),
            tenant_id=str(claims["tid"]),
            account_id=uuid.UUID(str(claims["acc"])),
            client_id=str(claims["cid"]),
            grant_id=uuid.UUID(str(claims["gid"])),
            scope=str(claims["scope"]),
            expires_at=int(claims["exp"]),
        )
    except (ValueError, TypeError) as exc:
        raise InvalidMcpToken("malformed claims") from exc
