"""Google and GitHub as login providers, their configuration and Tempa's own sign-in tokens (TEMPA-062).

No database: the providers run against mocked HTTP (httpx.MockTransport) and a local RSA key standing in for
Google's signing keys.
"""

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.providers import (
    GITHUB_TOKEN,
    GOOGLE_TOKEN,
    GitHubProvider,
    GoogleProvider,
    ProviderError,
    configured_providers,
    github_identity,
)
from tempa_api.auth.tokens import is_device_token
from tempa_api.auth.user_tokens import (
    InvalidUserToken,
    is_user_token,
    issue_login_code,
    issue_user_tokens,
    new_sign_in,
    pkce_challenge,
    redeem_login_code,
    verify_refresh_token,
    verify_user_token,
)
from tempa_api.config import Settings
from tempa_api.services.domains import domain_join_allowed

SECRET = "test-token-secret-0123456789abcdef-xyz"
CLIENT_ID = "google-client.apps.googleusercontent.com"
NONCE = "nonce-1234567890"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class _SigningKey:
    key: Any


class GoogleKeys:
    def get_signing_key_from_jwt(self, token: str) -> _SigningKey:
        return _SigningKey(_KEY.public_key())


def google_id_token(key: Any = None, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "1098765432",
        "email": "Ann@Acme-Corp.com",
        "email_verified": True,
        "hd": "acme-corp.com",
        "name": "Ann",
        "nonce": NONCE,
        "iat": now,
        "exp": now + 300,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key or _KEY, algorithm="RS256")


def google(http: httpx.Client | None = None) -> GoogleProvider:
    return GoogleProvider(CLIENT_ID, "google-secret", keys=GoogleKeys(), http=http)


# --- configuration ---------------------------------------------------------------------------------------


def test_providers_are_off_unless_configured() -> None:
    settings = Settings()
    assert settings.login_providers() == []
    assert configured_providers(settings) == {}


def test_a_complete_configuration_turns_a_provider_on() -> None:
    settings = Settings(
        token_secret=SECRET,
        google_client_id="gid",
        google_client_secret="gsecret",
        github_client_id="hid",
        github_client_secret="hsecret",
    )
    assert settings.login_providers() == ["google", "github"]
    providers = configured_providers(settings)
    assert [p.label for p in providers.values()] == ["Google", "GitHub"]
    assert settings.login_client("github") == ("hid", "hsecret")
    assert settings.login_client("entra") is None


@pytest.mark.parametrize(
    "values",
    [
        {"google_client_id": "gid"},
        {"google_client_secret": "gsecret"},
        {"github_client_id": "hid"},
        {"github_client_secret": "hsecret"},
        {"github_client_id": "hid", "github_client_secret": ""},
    ],
)
def test_half_a_configuration_refuses_to_start(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="or neither"):
        Settings(token_secret=SECRET, **values)  # type: ignore[arg-type]


def test_a_provider_needs_the_token_secret() -> None:
    with pytest.raises(ValidationError, match="TEMPA_TOKEN_SECRET"):
        Settings(google_client_id="gid", google_client_secret="gsecret")


def test_the_client_secret_is_not_in_the_settings_repr() -> None:
    settings = Settings(token_secret=SECRET, github_client_id="hid", github_client_secret="hsecret")
    assert "hsecret" not in repr(settings)


# --- Google ----------------------------------------------------------------------------------------------


def test_google_authorize_url_uses_pkce_state_and_nonce() -> None:
    url = google().authorize_url(
        redirect_uri="https://tempa.test/v1/auth/google/callback",
        state="st",
        nonce=NONCE,
        code_challenge="ch",
    )
    query = parse_qs(urlparse(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["code_challenge_method"] == ["S256"] and query["code_challenge"] == ["ch"]
    assert query["state"] == ["st"] and query["nonce"] == [NONCE]
    assert query["redirect_uri"] == ["https://tempa.test/v1/auth/google/callback"]
    assert query["scope"] == ["openid email profile"]


def test_google_identity_from_a_valid_id_token() -> None:
    identity = google().identity(google_id_token(), NONCE)
    assert identity == ProviderIdentity(
        provider="google",
        subject="1098765432",
        email="ann@acme-corp.com",
        email_verified=True,
        name="Ann",
        hosted_domain="acme-corp.com",
    )


def test_google_personal_account_has_no_hosted_domain_and_unverified_stays_unverified() -> None:
    identity = google().identity(google_id_token(hd=None, email_verified=False), NONCE)
    assert identity.hosted_domain is None and identity.email_verified is False
    assert google().identity(google_id_token(email_verified="true"), NONCE).email_verified is True


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: google_id_token(key=_OTHER_KEY), id="forged signature"),
        pytest.param(lambda: google_id_token(aud="someone-else"), id="another client"),
        pytest.param(lambda: google_id_token(iss="https://evil.example"), id="another issuer"),
        pytest.param(lambda: google_id_token(exp=int(time.time()) - 60), id="expired"),
        pytest.param(lambda: google_id_token(nonce="replayed"), id="another sign-in's nonce"),
        pytest.param(lambda: google_id_token(email=None), id="no e-mail"),
    ],
)
def test_google_refuses_bad_id_tokens(token: Any) -> None:
    with pytest.raises(ProviderError):
        google().identity(token(), NONCE)


def test_google_exchange_posts_the_verifier_and_reads_the_id_token() -> None:
    seen: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == GOOGLE_TOKEN
        seen.append(parse_qs(request.content.decode()))
        return httpx.Response(200, json={"access_token": "ya29.x", "id_token": google_id_token()})

    identity = google(httpx.Client(transport=httpx.MockTransport(handler))).exchange(
        code="the-code", redirect_uri="https://tempa.test/cb", code_verifier="ver", nonce=NONCE
    )
    assert identity.subject == "1098765432"
    assert seen[0]["code_verifier"] == ["ver"] and seen[0]["code"] == ["the-code"]
    assert seen[0]["redirect_uri"] == ["https://tempa.test/cb"]


def test_google_exchange_failure_names_no_secret() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Bad Request"})

    with pytest.raises(ProviderError) as caught:
        google(httpx.Client(transport=httpx.MockTransport(handler))).exchange(
            code="the-code", redirect_uri="https://tempa.test/cb", code_verifier="ver", nonce=NONCE
        )
    assert "google-secret" not in str(caught.value) and "the-code" not in str(caught.value)


# --- GitHub ----------------------------------------------------------------------------------------------


def github_api(user: dict[str, Any], emails: list[dict[str, Any]], seen: list[httpx.Request]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if str(request.url) == GITHUB_TOKEN:
            return httpx.Response(200, json={"access_token": "gho_x", "token_type": "bearer"})
        assert request.headers["authorization"] == "Bearer gho_x"
        if request.url.path == "/user":
            return httpx.Response(200, json=user)
        if request.url.path == "/user/emails":
            return httpx.Response(200, json=emails)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_github_authorize_url_uses_pkce_and_asks_for_the_e_mail_scope() -> None:
    url = GitHubProvider("hid", "hsecret").authorize_url(
        redirect_uri="https://tempa.test/v1/auth/github/callback", state="st", nonce="n", code_challenge="ch"
    )
    query = parse_qs(urlparse(url).query)
    assert url.startswith("https://github.com/login/oauth/authorize?")
    assert query["code_challenge_method"] == ["S256"] and query["state"] == ["st"]
    assert "user:email" in query["scope"][0]


def test_github_identity_is_the_verified_primary_address() -> None:
    seen: list[httpx.Request] = []
    client = github_api(
        {"id": 4242, "login": "ann", "name": None},
        [
            {"email": "ann@private.example", "primary": False, "verified": True},
            {"email": "Ann@Acme-Corp.com", "primary": True, "verified": True},
        ],
        seen,
    )
    identity = GitHubProvider("hid", "hsecret", http=client).exchange(
        code="the-code", redirect_uri="https://tempa.test/cb", code_verifier="ver", nonce=""
    )
    assert identity == ProviderIdentity(
        provider="github", subject="4242", email="ann@acme-corp.com", email_verified=True, name="ann"
    )
    posted = parse_qs(seen[0].content.decode())
    assert posted["code_verifier"] == ["ver"] and posted["client_secret"] == ["hsecret"]


def test_github_unverified_primary_is_unverified_even_with_other_verified_addresses() -> None:
    identity = github_identity(
        {"id": 1, "login": "x"},
        [
            {"email": "x@acme-corp.com", "primary": True, "verified": False},
            {"email": "x@other.example", "primary": False, "verified": True},
        ],
    )
    assert identity.email == "x@acme-corp.com" and identity.email_verified is False


def test_github_without_a_primary_address_is_refused() -> None:
    with pytest.raises(ProviderError, match="primary"):
        github_identity({"id": 1}, [{"email": "x@acme-corp.com", "primary": False, "verified": True}])


def test_github_refusal_names_no_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GITHUB_TOKEN:
            return httpx.Response(200, json={"access_token": "gho_secret"})
        return httpx.Response(401, json={"message": "Bad credentials"})

    with pytest.raises(ProviderError) as caught:
        GitHubProvider("hid", "hsecret", http=httpx.Client(transport=httpx.MockTransport(handler))).exchange(
            code="c", redirect_uri="https://tempa.test/cb", code_verifier="v", nonce=""
        )
    assert "gho_secret" not in str(caught.value)


# --- the hosted-domain rule ------------------------------------------------------------------------------


def _login(provider: str, hd: str | None) -> ProviderIdentity:
    return ProviderIdentity(provider, "s", "ann@acme-corp.com", True, hosted_domain=hd)


@pytest.mark.parametrize(
    ("login", "allowed"),
    [
        (_login("google", "acme-corp.com"), True),
        (_login("google", None), False),  # a personal Google account with a company address
        (_login("google", "other.example"), False),
        (_login("github", None), True),
        (None, True),
    ],
)
def test_a_google_login_joins_by_domain_only_with_that_hosted_domain(
    login: ProviderIdentity | None, allowed: bool
) -> None:
    assert domain_join_allowed(login, "acme-corp.com") is allowed


# --- Tempa's own tokens ----------------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    return Settings(public_url="https://tempa.test", token_secret=SECRET)


def sign_in_claims(settings: Settings) -> Any:
    return new_sign_in(
        settings,
        user_id=uuid.uuid4(),
        tenant_id="devleaps",
        account_id=uuid.uuid4(),
        provider="google",
        identity="1098765432",
        email="ann@acme-corp.com",
    )


def test_user_tokens_round_trip(settings: Settings) -> None:
    claims = sign_in_claims(settings)
    tokens = issue_user_tokens(settings, claims)
    access = verify_user_token(settings, tokens["access_token"])
    assert (access.user_id, access.tenant_id, access.account_id, access.provider) == (
        claims.user_id,
        "devleaps",
        claims.account_id,
        "google",
    )
    assert tokens["expires_in"] == settings.user_token_ttl_seconds
    assert is_user_token(settings, tokens["access_token"])
    assert not is_device_token(settings, tokens["access_token"])
    assert (
        verify_refresh_token(settings, tokens["refresh_token"]).session_expires_at
        == claims.session_expires_at
    )


def test_token_kinds_are_not_interchangeable(settings: Settings) -> None:
    tokens = issue_user_tokens(settings, sign_in_claims(settings))
    with pytest.raises(InvalidUserToken):
        verify_user_token(settings, tokens["refresh_token"])
    with pytest.raises(InvalidUserToken):
        verify_refresh_token(settings, tokens["access_token"])
    assert not is_user_token(settings, tokens["refresh_token"])


def test_forged_and_expired_user_tokens_are_refused(settings: Settings) -> None:
    forged = Settings(public_url="https://tempa.test", token_secret="another-secret-0123456789abcdefghijkl")
    with pytest.raises(InvalidUserToken):
        verify_user_token(settings, issue_user_tokens(forged, sign_in_claims(forged))["access_token"])
    payload = jwt.decode(
        issue_user_tokens(settings, sign_in_claims(settings))["access_token"],
        options={"verify_signature": False},
    )
    payload["exp"] = int(time.time()) - 1
    with pytest.raises(InvalidUserToken):
        verify_user_token(settings, jwt.encode(payload, SECRET, algorithm="HS256"))


def test_no_access_token_outlives_the_sign_in(settings: Settings) -> None:
    claims = sign_in_claims(settings)
    ending = type(claims)(**{**claims.__dict__, "session_expires_at": int(time.time()) + 90})
    assert issue_user_tokens(settings, ending)["expires_in"] <= 90
    ended = type(claims)(**{**claims.__dict__, "session_expires_at": int(time.time()) - 1})
    with pytest.raises(InvalidUserToken, match="ended"):
        issue_user_tokens(settings, ended)


def test_a_login_code_needs_its_verifier_and_works_once(settings: Settings) -> None:
    verifier = "v" * 43
    code = issue_login_code(
        settings, sign_in_claims(settings), code_challenge=pkce_challenge(verifier), accepted=[{"node": "x"}]
    )
    spent: set[str] = (
        set()
    )  # stands in for Postgres (`user_sessions.spend_code`, tests/test_user_sessions.py)

    def spend(jti: str, expires_at: int) -> bool:
        if jti in spent:
            return False
        spent.add(jti)
        return True

    with pytest.raises(InvalidUserToken, match="verifier"):
        redeem_login_code(settings, code, "w" * 43, spend)
    claims, accepted = redeem_login_code(settings, code, verifier, spend)
    assert claims.tenant_id == "devleaps" and accepted == [{"node": "x"}]
    with pytest.raises(InvalidUserToken, match="already used"):
        redeem_login_code(settings, code, verifier, spend)
    assert json.dumps(accepted)
