"""Any OpenID Connect provider as a login (TEMPA-336): its configuration and the provider against a fake OIDC
server (`tests/oidc_fake.py`). No database; the sign-in flow through the routes is in test_oidc_login.py."""

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from pydantic import SecretStr, ValidationError

from tempa_api.auth.generic_oidc import (
    ClaimMapping,
    endpoint_allowed,
    groups_of,
    identity_from_claims,
    parse_discovery,
    signing_keys,
)
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.providers import ProviderError, configured_providers
from tempa_api.config import Settings, issuer_allowed
from tempa_api.csp import page_policy
from tempa_api.services.login_policy import LoginPolicy, refusal
from tests.oidc_fake import CLIENT_ID, CLIENT_SECRET, ISSUER, KEY, OTHER_KEY, FakeOidc, jwk, s256

SECRET = "test-token-secret-0123456789abcdef-xyz"
REDIRECT = "https://tempa.test/v1/auth/oidc/callback"


def oidc_settings(**values: Any) -> Settings:
    base: dict[str, Any] = {
        "token_secret": SECRET,
        "oidc_issuer": ISSUER,
        "oidc_client_id": CLIENT_ID,
        "oidc_client_secret": CLIENT_SECRET,
    }
    return Settings(**base | values)


def sign_in(fake: FakeOidc, **provider: Any) -> ProviderIdentity:
    """The whole provider part: the authorize URL, the person signs in, the code is exchanged."""
    oidc = fake.provider(**provider)
    verifier = "verifier-0123456789-0123456789-0123456789"
    url = oidc.authorize_url(redirect_uri=REDIRECT, state="st", nonce="n-1", code_challenge=s256(verifier))
    fake.authorized(url)
    return oidc.exchange(code="the-code", redirect_uri=REDIRECT, code_verifier=verifier, nonce="n-1")


# --- configuration ---------------------------------------------------------------------------------------


def test_the_provider_is_off_unless_configured() -> None:
    assert "oidc" not in Settings(token_secret=SECRET).login_providers()


def test_a_complete_configuration_turns_it_on_with_its_display_name() -> None:
    settings = oidc_settings(oidc_display_name="Acme SSO")
    assert settings.login_providers() == ["oidc"]
    providers = configured_providers(settings)
    assert [(p.name, p.label) for p in providers.values()] == [("oidc", "Acme SSO")]
    assert CLIENT_SECRET not in repr(settings) and CLIENT_SECRET not in repr(providers["oidc"])


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"oidc_issuer": ISSUER}, "TEMPA_OIDC_CLIENT_ID, TEMPA_OIDC_CLIENT_SECRET missing"),
        ({"oidc_issuer": ISSUER, "oidc_client_id": CLIENT_ID}, "TEMPA_OIDC_CLIENT_SECRET missing"),
        ({"oidc_client_id": CLIENT_ID, "oidc_client_secret": "s"}, "TEMPA_OIDC_ISSUER missing"),
    ],
)
def test_half_a_configuration_refuses_to_start(values: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(token_secret=SECRET, **values)  # type: ignore[arg-type]


def test_a_plain_http_issuer_is_only_for_localhost() -> None:
    with pytest.raises(ValidationError, match="https"):
        oidc_settings(oidc_issuer="http://keycloak.acme.example/realms/acme")
    assert oidc_settings(oidc_issuer="http://localhost:8080/realms/tempa").oidc_enabled()


def test_scopes_need_openid_and_the_provider_needs_the_token_secret() -> None:
    with pytest.raises(ValidationError, match="openid"):
        oidc_settings(oidc_scopes="email profile")
    with pytest.raises(ValidationError, match="TEMPA_TOKEN_SECRET"):
        Settings(oidc_issuer=ISSUER, oidc_client_id=CLIENT_ID, oidc_client_secret=SecretStr(CLIENT_SECRET))


@pytest.mark.parametrize(
    ("issuer", "allowed"),
    [
        ("https://sso.acme.example/realms/acme", True),
        ("http://127.0.0.1:8080/realms/tempa", True),
        ("http://sso.acme.example", False),
        ("https://user:pw@sso.acme.example", False),
        ("https://sso.acme.example/?x=1", False),
        ("ftp://sso.acme.example", False),
        ("not a url", False),
    ],
)
def test_issuer_allowed(issuer: str, allowed: bool) -> None:
    assert issuer_allowed(issuer) is allowed


def test_group_roles_only_with_a_groups_claim_and_only_in_the_home_tenant() -> None:
    assert not oidc_settings().oidc_group_roles("devleaps")
    with_groups = oidc_settings(oidc_groups_claim="groups", tenant_id="devleaps")
    assert with_groups.oidc_group_roles("devleaps")
    assert not with_groups.oidc_group_roles("acme")


def test_the_issuer_may_be_a_form_target_of_tempas_pages() -> None:
    assert "https://idp.example" in page_policy(oidc_settings())
    assert "https://idp.example" not in page_policy(Settings())


def test_an_oidc_login_proves_mfa_only_with_amr_and_can_be_required() -> None:
    policy = LoginPolicy(allowed_providers=["oidc"], require_mfa=True)
    assert refusal(policy, "oidc", True) is None
    refused = refusal(policy, "oidc", False)
    assert refused is not None and refused.reason == "mfa_required"
    assert refusal(LoginPolicy(allowed_providers=["entra"]), "oidc", True) is not None


# --- discovery and keys ----------------------------------------------------------------------------------


def test_discovery_must_name_the_configured_issuer() -> None:
    fake = FakeOidc()
    with pytest.raises(ProviderError, match="another issuer"):
        parse_discovery("https://other.example", fake.discovery)


def test_discovery_endpoints_must_be_https() -> None:
    fake = FakeOidc(discovery={"token_endpoint": "http://idp.example/oidc/token"})
    with pytest.raises(ProviderError, match="token_endpoint"):
        parse_discovery(ISSUER, fake.discovery)
    assert not endpoint_allowed("https://user:pw@idp.example/token")


def test_the_form_carries_the_secret_only_when_the_provider_takes_no_basic() -> None:
    fake = FakeOidc()
    assert not parse_discovery(ISSUER, fake.discovery).form_auth
    fake.discovery["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    assert parse_discovery(ISSUER, fake.discovery).form_auth


def test_symmetric_and_encryption_keys_are_never_signing_keys() -> None:
    keys = [
        {"kty": "oct", "k": "c2VjcmV0", "kid": "hmac"},
        jwk(KEY, "enc") | {"use": "enc", "alg": "RSA-OAEP"},
        jwk(KEY, "k1"),
        jwk(KEY, "hs") | {"alg": "HS256"},
    ]
    assert [k["kid"] for k in signing_keys({"keys": keys})] == ["k1"]


# --- the sign-in -----------------------------------------------------------------------------------------


def test_the_authorize_url_comes_from_discovery_with_pkce_state_and_nonce() -> None:
    fake = FakeOidc()
    url = fake.provider().authorize_url(redirect_uri=REDIRECT, state="st", nonce="n-1", code_challenge="ch")
    query = parse_qs(urlparse(url).query)
    assert url.startswith(f"{ISSUER}/authorize?")
    assert query["code_challenge_method"] == ["S256"] and query["code_challenge"] == ["ch"]
    assert query["state"] == ["st"] and query["nonce"] == ["n-1"] and query["redirect_uri"] == [REDIRECT]
    assert query["scope"] == ["openid email profile"] and query["client_id"] == [CLIENT_ID]


def test_a_sign_in_gives_the_person_with_groups_and_mfa() -> None:
    fake = FakeOidc()
    fake.person(groups=["platform", "data"], amr=["pwd", "mfa"])
    identity = sign_in(fake)
    assert identity == ProviderIdentity(
        provider="oidc",
        subject="kc-ann",
        email="ann@acme-corp.com",
        email_verified=True,
        name="Ann",
        mfa=True,
        groups=("platform", "data"),
    )
    token = next(r for r in fake.requests if r.url.path.endswith("/token"))
    assert token.headers["authorization"].startswith("Basic ")
    assert CLIENT_SECRET not in token.content.decode()


def test_discovery_and_keys_are_fetched_once_for_several_sign_ins() -> None:
    fake = FakeOidc()
    fake.person()
    oidc = fake.provider()
    for _ in range(2):
        url = oidc.authorize_url(
            redirect_uri=REDIRECT, state="st", nonce="n-1", code_challenge=s256("v" * 43)
        )
        fake.authorized(url)
        oidc.exchange(code="the-code", redirect_uri=REDIRECT, code_verifier="v" * 43, nonce="n-1")
    paths = [r.url.path for r in fake.requests]
    assert paths.count("/oidc/.well-known/openid-configuration") == 1 and paths.count("/oidc/keys") == 1


def test_a_rotated_key_is_fetched_again() -> None:
    fake = FakeOidc()
    fake.person()
    oidc = fake.provider()
    sign_in_with(oidc, fake)
    fake.keys = [jwk(OTHER_KEY, "k2")]
    fake.signing_key, fake.kid = OTHER_KEY, "k2"
    assert sign_in_with(oidc, fake).subject == "kc-ann"


def sign_in_with(oidc: Any, fake: FakeOidc) -> ProviderIdentity:
    url = oidc.authorize_url(redirect_uri=REDIRECT, state="st", nonce="n-1", code_challenge=s256("v" * 43))
    fake.authorized(url)
    identity: ProviderIdentity = oidc.exchange(
        code="the-code", redirect_uri=REDIRECT, code_verifier="v" * 43, nonce="n-1"
    )
    return identity


def test_the_secret_goes_in_the_form_when_the_provider_wants_it_there() -> None:
    fake = FakeOidc(discovery={"token_endpoint_auth_methods_supported": ["client_secret_post"]})
    fake.person()
    sign_in(fake)
    token = next(r for r in fake.requests if r.url.path.endswith("/token"))
    assert "authorization" not in token.headers and f"client_secret={CLIENT_SECRET}" in token.content.decode()


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({"iss": "https://evil.example"}, id="another issuer"),
        pytest.param({"aud": "someone-else"}, id="another client"),
        pytest.param({"aud": [CLIENT_ID, "other"], "azp": "other"}, id="several audiences, azp another"),
        pytest.param({"exp": int(time.time()) - 600}, id="expired"),
        pytest.param({"nonce": "replayed"}, id="another sign-in's nonce"),
        pytest.param({"sub": None}, id="no subject"),
        pytest.param({"email": None}, id="no e-mail"),
    ],
)
def test_bad_id_tokens_are_refused(claims: dict[str, Any]) -> None:
    fake = FakeOidc()
    fake.person(**claims)
    fake.userinfo = None
    with pytest.raises(ProviderError):
        sign_in(fake)


def test_a_token_signed_with_another_key_is_refused() -> None:
    fake = FakeOidc()
    fake.person()
    fake.signing_key = OTHER_KEY
    with pytest.raises(ProviderError, match="not valid"):
        sign_in(fake)


def test_an_hmac_token_signed_with_the_public_key_is_refused() -> None:
    """Algorithm confusion: a token whose `alg` is HS256, its 'secret' the provider's public key."""
    fake = FakeOidc()
    fake.person()
    oidc = fake.provider()
    url = oidc.authorize_url(redirect_uri=REDIRECT, state="st", nonce="n-1", code_challenge="c")
    fake.authorized(url)
    forged = jwt.encode(
        {"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "exp": int(time.time()) + 60, "iat": 1, "nonce": "n-1"},
        "not-the-key-but-anything",
        algorithm="HS256",
    )
    found = oidc.discovery(fake.client())
    with pytest.raises(ProviderError, match="algorithm"):
        oidc.verify(fake.client(), found, forged, "n-1")


def test_a_missing_claim_is_read_from_userinfo_about_the_same_person() -> None:
    fake = FakeOidc()
    fake.person(email=None, groups=None)
    fake.userinfo = {
        "sub": "kc-ann",
        "email": "ann@acme-corp.com",
        "email_verified": True,
        "groups": ["data"],
    }
    identity = sign_in(fake)
    assert identity.email == "ann@acme-corp.com" and identity.groups == ("data",)
    fake.userinfo = {"sub": "kc-bob", "email": "bob@acme-corp.com"}
    with pytest.raises(ProviderError, match="someone else"):
        sign_in(fake)


def test_an_unverified_address_stays_unverified() -> None:
    fake = FakeOidc()
    fake.person(email_verified=False)
    assert sign_in(fake).email_verified is False


def test_an_address_from_another_claim_never_counts_as_verified() -> None:
    claims = {"sub": "s", "upn": "Ann@Acme-Corp.com", "email_verified": True}
    identity = identity_from_claims(claims, ClaimMapping(email="upn"))
    assert identity.email == "ann@acme-corp.com" and identity.email_verified is False


def test_groups_claims_of_several_shapes() -> None:
    assert groups_of(["/acme/data", " data ", "data", 3, ""]) == ("/acme/data", "data")
    assert groups_of("platform") == ("platform",)
    assert groups_of(None) == () and groups_of({"a": 1}) == ()
    claims = {"sub": "s", "email": "a@acme.example", "groups": ["x"]}
    assert identity_from_claims(claims, ClaimMapping()).groups == ()
