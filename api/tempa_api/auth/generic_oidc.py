"""Any OpenID Connect provider as a login (TEMPA-336): Keycloak, Authentik, Okta, Zitadel and the like.

Configured with `TEMPA_OIDC_*` (docs/auth.md "Your own OIDC provider"). Like Google (`auth/providers.py`) it
turns an authorization code into a `ProviderIdentity` and nothing more; the sign-in flow, the tenant and the
accounts are the same for every provider (`routes/signin.py`).

- **Discovery**: `<issuer>/.well-known/openid-configuration` gives the endpoints and the key set. Its `issuer`
  must be the configured one exactly (OpenID Connect Discovery 4.3), and every endpoint https (http only on a
  loopback host). Kept for an hour; the key set is fetched again when a token names a key it does not hold.
- **The sign-in**: authorization code flow with PKCE (S256), a state and a nonce; the client authenticates at
  the token endpoint with its secret (HTTP Basic, or in the form when the provider only offers that).
- **The ID token**: signature against the provider's keys (asymmetric algorithms only: a symmetric key in the
  set is never used), issuer, audience (our client id), `azp` when there are several audiences, expiry, and
  the nonce of this sign-in.
- **Claims**: the subject is `sub`. The e-mail comes from `TEMPA_OIDC_EMAIL_CLAIM` (default `email`) and
  counts as verified only when it is the standard `email` claim and `email_verified` is true. The name comes
  from `TEMPA_OIDC_NAME_CLAIM`, the groups from `TEMPA_OIDC_GROUPS_CLAIM` (a list of strings, or one string).
  A claim the ID token lacks is read from the userinfo endpoint, whose `sub` must be the ID token's.
- **MFA**: proven when the ID token's `amr` contains `mfa` (RFC 8176), as for Google.

Tokens from the provider are used once, inside `exchange`, and never logged or stored.
"""

import base64
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.provider_http import TIMEOUT, ProviderError
from tempa_api.auth.provider_http import client as _client
from tempa_api.auth.provider_http import post_form as _post_form
from tempa_api.config import LOOPBACK_HOSTS, Settings
from tempa_api.services.login_policy import mfa_in_amr

DISCOVERY_PATH = "/.well-known/openid-configuration"
DISCOVERY_TTL_SECONDS = 3600.0
SIGNING_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
"""The ID token algorithms Tempa accepts: asymmetric only, so a key the provider publishes can never be used
as an HMAC secret (algorithm confusion). `none` and `HS*` are refused."""
MAX_GROUPS = 500
"""Groups kept from one sign-in; a claim with more is cut (the roles come from the first ones only)."""


@dataclass(frozen=True)
class ClaimMapping:
    email: str = "email"
    name: str = "name"
    groups: str | None = None


@dataclass(frozen=True)
class Discovery:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None
    form_auth: bool
    """The token endpoint takes the client secret in the form (`client_secret_post`), not HTTP Basic."""


def endpoint_allowed(url: str) -> bool:
    """https with a host and no credentials; http only on a loopback host. Pure."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if not parts.hostname or parts.username or parts.password or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS)


def parse_discovery(issuer: str, body: Any) -> Discovery:
    """The parts of a discovery document Tempa uses, after checking it is the issuer's own. Pure."""
    if not isinstance(body, dict):
        raise ProviderError("the provider's discovery document is not a JSON object")
    if body.get("issuer") != issuer:
        raise ProviderError("the provider's discovery document names another issuer than TEMPA_OIDC_ISSUER")
    endpoints: dict[str, str] = {}
    for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        value = body.get(name)
        if not isinstance(value, str) or not endpoint_allowed(value):
            raise ProviderError(f"the provider's {name} is missing or not https")
        endpoints[name] = value
    userinfo = body.get("userinfo_endpoint")
    methods = body.get("token_endpoint_auth_methods_supported")
    # Basic is the default (OpenID Connect Core 9); the form only when the provider names it and not Basic.
    form_auth = (
        isinstance(methods, list) and "client_secret_post" in methods and "client_secret_basic" not in methods
    )
    return Discovery(
        authorization_endpoint=endpoints["authorization_endpoint"],
        token_endpoint=endpoints["token_endpoint"],
        jwks_uri=endpoints["jwks_uri"],
        userinfo_endpoint=userinfo if isinstance(userinfo, str) and endpoint_allowed(userinfo) else None,
        form_auth=form_auth,
    )


def signing_keys(body: Any) -> list[dict[str, Any]]:
    """The signing keys of a JWKS document: asymmetric (never `oct`), for signatures. Pure."""
    if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
        raise ProviderError("the provider's key set is not a JWKS document")
    return [
        raw
        for raw in body["keys"]
        if isinstance(raw, dict)
        and raw.get("kty") in ("RSA", "EC", "OKP")
        and raw.get("use") in (None, "sig")
        and raw.get("alg") in (None, *SIGNING_ALGORITHMS)
    ]


def pick_key(keys: list[dict[str, Any]], kid: Any, algorithm: str) -> jwt.PyJWK | None:
    """The one key that can check a token with header `kid` and `alg`, or None. Pure."""
    found = []
    for raw in keys:
        if (kid and raw.get("kid") != kid) or raw.get("alg") not in (None, algorithm):
            continue
        try:
            found.append(jwt.PyJWK(raw, algorithm))
        except jwt.PyJWTError:
            continue  # the key's type does not fit the algorithm
    return found[0] if len(found) == 1 else None


def _string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def groups_of(value: Any) -> tuple[str, ...]:
    """A groups claim as distinct strings in order: a list of strings, or one string. Pure."""
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    groups = dict.fromkeys(g.strip() for g in items if isinstance(g, str) and g.strip())
    return tuple(groups)[:MAX_GROUPS]


def identity_from_claims(claims: dict[str, Any], mapping: ClaimMapping) -> ProviderIdentity:
    """The person verified claims describe, by the installation's claim mapping. Pure."""
    email = _string(claims.get(mapping.email))
    if email is None or "@" not in email:
        raise ProviderError(f"the provider shared no e-mail address in the {mapping.email} claim")
    verified = claims.get("email_verified")
    return ProviderIdentity(
        provider="oidc",
        subject=str(claims["sub"]),
        email=email.lower(),
        # Only the standard claim has a standard `email_verified` that speaks about it.
        email_verified=mapping.email == "email" and (verified is True or verified == "true"),
        name=_string(claims.get(mapping.name)),
        mfa=mfa_in_amr(claims.get("amr")),
        groups=groups_of(claims.get(mapping.groups)) if mapping.groups else (),
    )


@dataclass
class GenericOidcProvider:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    scopes: str = "openid email profile"
    label: str = "Single sign-on"
    claims: ClaimMapping = field(default_factory=ClaimMapping)
    http: httpx.Client | None = None
    clock: Callable[[], float] = time.monotonic
    name: str = "oidc"
    _discovery: tuple[float, Discovery] | None = field(default=None, repr=False)
    _keys: list[dict[str, Any]] = field(default_factory=list, repr=False)

    def discovery(self, client: httpx.Client) -> Discovery:
        """The provider's endpoints, from its discovery document (kept for an hour)."""
        if self._discovery is not None and self.clock() - self._discovery[0] < DISCOVERY_TTL_SECONDS:
            return self._discovery[1]
        found = parse_discovery(self.issuer, _get_json(client, self.issuer.rstrip("/") + DISCOVERY_PATH))
        self._discovery = (self.clock(), found)
        return found

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        with _client(self.http) as client:
            endpoint = self.discovery(client).authorization_endpoint
        query = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": self.scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        separator = "&" if "?" in endpoint else "?"
        return f"{endpoint}{separator}{urlencode(query)}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> ProviderIdentity:
        with _client(self.http) as client:
            found = self.discovery(client)
            form = {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            }
            headers: dict[str, str] = {}
            if found.form_auth:
                form |= {"client_id": self.client_id, "client_secret": self.client_secret}
            else:
                headers["authorization"] = _basic(self.client_id, self.client_secret)
            body = _post_form(client, found.token_endpoint, form, headers=headers)
            id_token = body.get("id_token")
            if not isinstance(id_token, str) or not id_token:
                raise ProviderError("the provider returned no ID token (is the openid scope allowed?)")
            claims = self.verify(client, found, id_token, nonce)
            access_token = body.get("access_token")
            if self._lacks_claims(claims) and found.userinfo_endpoint and isinstance(access_token, str):
                claims = self._with_userinfo(client, found.userinfo_endpoint, access_token, claims)
        return identity_from_claims(claims, self.claims)

    def verify(self, client: httpx.Client, found: Discovery, id_token: str, nonce: str) -> dict[str, Any]:
        """The ID token's claims, after checking it is the provider's, for us, current and this sign-in's."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise ProviderError(f"the ID token is not valid ({type(exc).__name__})") from exc
        algorithm = header.get("alg")
        if algorithm not in SIGNING_ALGORITHMS:
            raise ProviderError("the ID token is not signed with an algorithm Tempa accepts")
        key = self._key(client, found, header.get("kid"), str(algorithm))
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key.key,
                algorithms=[str(algorithm)],
                audience=self.client_id,
                issuer=self.issuer,
                leeway=60,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise ProviderError(f"the ID token is not valid ({type(exc).__name__})") from exc
        audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        if len(audiences) > 1 and claims.get("azp") != self.client_id:
            raise ProviderError("the ID token was issued to another client (azp)")
        if not nonce or claims.get("nonce") != nonce:
            raise ProviderError("the ID token does not belong to this sign-in (nonce)")
        return claims

    def _key(self, client: httpx.Client, found: Discovery, kid: Any, algorithm: str) -> jwt.PyJWK:
        """The signing key a token names; the key set is fetched again once when it does not hold it (the
        provider rotated its keys)."""
        key = pick_key(self._keys, kid, algorithm) if self._keys else None
        if key is None:
            self._keys = signing_keys(_get_json(client, found.jwks_uri))
            key = pick_key(self._keys, kid, algorithm)
        if key is None:
            raise ProviderError("the ID token is signed with a key the provider does not publish")
        return key

    def _lacks_claims(self, claims: dict[str, Any]) -> bool:
        wanted = [self.claims.email] + ([self.claims.groups] if self.claims.groups else [])
        return any(claims.get(name) is None for name in wanted)

    def _with_userinfo(
        self, client: httpx.Client, endpoint: str, access_token: str, claims: dict[str, Any]
    ) -> dict[str, Any]:
        """The ID token's claims, completed from the userinfo endpoint (OpenID Connect Core 5.3): only a
        response about the same `sub`; the ID token's own claims win. A provider that answers nothing there
        leaves them as they are (a person in no group often has no groups claim at all)."""
        try:
            info = _get_json(client, endpoint, token=access_token)
        except ProviderError:
            return claims
        if not isinstance(info, dict) or info.get("sub") != claims["sub"]:
            raise ProviderError("the provider's userinfo answer is about someone else")
        return info | claims


def _basic(client_id: str, secret: str) -> str:
    """HTTP Basic for the token endpoint: both parts form-encoded first (RFC 6749 2.3.1)."""
    pair = f"{urlencode({'': client_id})[1:]}:{urlencode({'': secret})[1:]}"
    return "Basic " + base64.b64encode(pair.encode()).decode()


def _get_json(client: httpx.Client, url: str, *, token: str | None = None) -> Any:
    headers = {"accept": "application/json"} | ({"authorization": f"Bearer {token}"} if token else {})
    try:
        response = client.get(url, headers=headers, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        raise ProviderError(f"the provider could not be reached ({type(exc).__name__})") from exc
    if response.status_code != 200:
        raise ProviderError(f"the provider answered HTTP {response.status_code} for {urlsplit(url).path}")
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderError(f"the provider sent no JSON for {urlsplit(url).path}") from exc


def from_settings(settings: Settings) -> GenericOidcProvider:
    """The provider of a configured installation (`Settings.oidc_enabled`)."""
    assert settings.oidc_issuer and settings.oidc_client_id and settings.oidc_client_secret
    return GenericOidcProvider(
        issuer=settings.oidc_issuer,
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret.get_secret_value(),
        scopes=settings.oidc_scopes,
        label=settings.oidc_display_name,
        claims=ClaimMapping(
            email=settings.oidc_email_claim, name=settings.oidc_name_claim, groups=settings.oidc_groups_claim
        ),
    )
