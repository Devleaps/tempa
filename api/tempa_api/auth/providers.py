"""Google and GitHub sign-in (TEMPA-062): tempa-api runs the provider's login itself.

Each provider turns an authorization code into a `ProviderIdentity` and nothing more; tenant choice, accounts
and tokens happen after it (`routes/signin.py`, `services/accounts.py`). Both use the authorization code flow
with PKCE (S256) and a state; Google is OpenID Connect and also gets a nonce in its ID token.

- **Google**: the ID token is verified against Google's keys (signature, issuer, audience = our client id,
  expiry, nonce). `email_verified` is honoured as Google sends it; `hd` (the Google Workspace domain managing
  the account) is kept on the identity for the domain-join rule.
- **GitHub**: an OAuth app (not OIDC). The person is `GET /user` (the numeric id is the subject: logins can
  be renamed), the e-mail is the **primary** address from `GET /user/emails`, verified only when GitHub says
  that address is verified. Another verified address of the account never stands in for an unverified
  primary one.

Tokens from the providers are used once, inside `exchange`, and never logged or stored. Any other OpenID
Connect provider (TEMPA-336) is `auth/generic_oidc.py`.
"""

from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx
import jwt

from tempa_api.auth.generic_oidc import from_settings as oidc_from_settings
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.provider_http import TIMEOUT
from tempa_api.auth.provider_http import ProviderError as ProviderError
from tempa_api.auth.provider_http import client as _client
from tempa_api.auth.provider_http import post_form as _post_form
from tempa_api.config import Settings, SettingsDep
from tempa_api.services.login_policy import mfa_in_amr


class LoginProvider(Protocol):
    name: str
    """`google`, `github` or `oidc`: the identity's provider and the path segment of its routes."""
    label: str
    """How the login pages name it: "Google", "GitHub", the OIDC provider's display name."""

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str: ...

    def exchange(
        self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str
    ) -> ProviderIdentity: ...


class SigningKeySource(Protocol):
    def get_signing_key_from_jwt(self, token: str) -> Any: ...


GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_KEYS = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ["https://accounts.google.com", "accounts.google.com"]


def _flag(value: Any) -> bool:
    """Google sends `email_verified` as a boolean (sometimes as the string "true")."""
    return value is True or (isinstance(value, str) and value.lower() == "true")


@dataclass
class GoogleProvider:
    client_id: str
    client_secret: str
    keys: SigningKeySource | None = None
    http: httpx.Client | None = None
    name: str = "google"
    label: str = "Google"

    def __post_init__(self) -> None:
        if self.keys is None:
            self.keys = jwt.PyJWKClient(GOOGLE_KEYS, cache_keys=True)

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        query = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{GOOGLE_AUTHORIZE}?{urlencode(query)}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> ProviderIdentity:
        with _client(self.http) as client:
            body = _post_form(
                client,
                GOOGLE_TOKEN,
                {
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": code_verifier,
                },
            )
        id_token = body.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise ProviderError("Google returned no ID token")
        return self.identity(id_token, nonce)

    def identity(self, id_token: str, nonce: str) -> ProviderIdentity:
        """The person an ID token vouches for, after checking it is Google's, for us, current and ours."""
        assert self.keys is not None
        try:
            key = self.keys.get_signing_key_from_jwt(id_token)
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                audience=self.client_id,
                issuer=GOOGLE_ISSUERS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except (jwt.PyJWTError, KeyError) as exc:
            raise ProviderError(f"the Google ID token is not valid ({type(exc).__name__})") from exc
        if not nonce or claims.get("nonce") != nonce:
            raise ProviderError("the Google ID token does not belong to this sign-in (nonce)")
        email = str(claims.get("email") or "").strip().lower()
        if not email:
            raise ProviderError("Google did not share an e-mail address; allow the e-mail scope")
        hd = claims.get("hd")
        return ProviderIdentity(
            provider="google",
            subject=str(claims["sub"]),
            email=email,
            email_verified=_flag(claims.get("email_verified")),
            name=claims.get("name") or None,
            hosted_domain=str(hd).strip().lower() if hd else None,
            mfa=mfa_in_amr(claims.get("amr")),  # TEMPA-067: only when Google says so
        )


GITHUB_AUTHORIZE = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"
GITHUB_API = "https://api.github.com"


@dataclass
class GitHubProvider:
    client_id: str
    client_secret: str
    http: httpx.Client | None = None
    name: str = "github"
    label: str = "GitHub"

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        query = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": "read:user user:email",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "allow_signup": "false",
        }
        return f"{GITHUB_AUTHORIZE}?{urlencode(query)}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> ProviderIdentity:
        with _client(self.http) as client:
            body = _post_form(
                client,
                GITHUB_TOKEN,
                {
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": code_verifier,
                },
            )
            token = body.get("access_token")
            if not isinstance(token, str) or not token:
                raise ProviderError("GitHub returned no access token")
            user = self._get(client, token, "/user")
            emails = self._get(client, token, "/user/emails")
        if not isinstance(user, dict) or not isinstance(user.get("id"), int):
            raise ProviderError("GitHub did not say who signed in")
        if not isinstance(emails, list):
            raise ProviderError("GitHub did not share the account's e-mail addresses (scope user:email)")
        return github_identity(user, emails)

    @staticmethod
    def _get(client: httpx.Client, token: str, path: str) -> Any:
        try:
            response = client.get(
                f"{GITHUB_API}{path}",
                headers={
                    "authorization": f"Bearer {token}",
                    "accept": "application/vnd.github+json",
                    "x-github-api-version": "2022-11-28",
                },
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"GitHub could not be reached ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise ProviderError(f"GitHub refused {path} (HTTP {response.status_code})")
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"GitHub sent no JSON for {path}") from exc


def github_identity(user: dict[str, Any], emails: list[Any]) -> ProviderIdentity:
    """The identity of a GitHub user: the primary address, verified only when GitHub verified that address."""
    primary = next((e for e in emails if isinstance(e, dict) and e.get("primary") is True), None)
    if primary is None or not str(primary.get("email") or "").strip():
        raise ProviderError("your GitHub account has no primary e-mail address")
    return ProviderIdentity(
        provider="github",
        subject=str(user["id"]),
        email=str(primary["email"]).strip().lower(),
        email_verified=primary.get("verified") is True,
        name=(user.get("name") or user.get("login") or None),
    )


def configured_providers(settings: Settings) -> dict[str, LoginProvider]:
    """The providers this installation has a complete configuration for (TEMPA-062), by name."""
    providers: dict[str, LoginProvider] = {}
    for name in settings.login_providers():
        if name == "oidc":
            providers[name] = _oidc(settings)
            continue
        client = settings.login_client(name)
        assert client is not None
        providers[name] = _provider(name, *client)
    return providers


def get_login_providers(settings: SettingsDep) -> dict[str, LoginProvider]:
    """FastAPI dependency: the configured providers (tests replace them with fakes)."""
    return configured_providers(settings)


_cache: dict[tuple[str, str, str], LoginProvider] = {}


def _provider(name: str, client_id: str, client_secret: str) -> LoginProvider:
    """One instance per configuration, so Google's signing keys are cached between sign-ins."""
    key = (name, client_id, client_secret)
    if key not in _cache:
        _cache[key] = (
            GoogleProvider(client_id, client_secret)
            if name == "google"
            else GitHubProvider(client_id, client_secret)
        )
    return _cache[key]


_oidc_cache: dict[tuple[Any, ...], LoginProvider] = {}


def _oidc(settings: Settings) -> LoginProvider:
    """One OIDC provider per configuration (TEMPA-336), keeping its discovery and keys."""
    key = (
        settings.oidc_issuer,
        settings.oidc_client_id,
        settings.oidc_client_secret.get_secret_value() if settings.oidc_client_secret else None,
        settings.oidc_scopes,
        settings.oidc_display_name,
        settings.oidc_email_claim,
        settings.oidc_name_claim,
        settings.oidc_groups_claim,
    )
    if key not in _oidc_cache:
        _oidc_cache[key] = oidc_from_settings(settings)
    return _oidc_cache[key]
