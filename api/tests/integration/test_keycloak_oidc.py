"""The generic OIDC login (TEMPA-336) against a real Keycloak: discovery, the authorization code flow with
PKCE through Keycloak's own login form, the token exchange with the client secret, the ID token's signature
and the claim mapping (e-mail, name, groups).

Needs Keycloak with the realm in tests/fixtures/keycloak (CI job `keycloak`, docs/auth.md "Your own OIDC
provider"):

    docker run -d --name tempa-keycloak -p 8080:8080 \
      -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin \
      -v "$PWD/api/tests/fixtures/keycloak:/opt/keycloak/data/import:ro" \
      quay.io/keycloak/keycloak:26.0.7 start-dev --import-realm
    TEMPA_TEST_KEYCLOAK_URL=http://localhost:8080 uv run pytest -m keycloak tests/integration
"""

import html
import os
import re
import secrets
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tempa_api.auth.generic_oidc import ClaimMapping, GenericOidcProvider
from tempa_api.auth.identity import ProviderIdentity
from tempa_api.auth.oidc import pkce_pair
from tempa_api.auth.provider_http import ProviderError

KEYCLOAK_URL = os.environ.get("TEMPA_TEST_KEYCLOAK_URL", "").rstrip("/")
ISSUER = f"{KEYCLOAK_URL}/realms/tempa"
CLIENT_ID = "tempa"
CLIENT_SECRET = "tempa-keycloak-test-secret"  # noqa: S105 - the test realm's client, in tests/fixtures/keycloak
REDIRECT = "http://127.0.0.1:8000/v1/auth/oidc/callback"
LOGIN_FORM = re.compile(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"')
FEEDBACK = re.compile(r"(?:kc-feedback-text|input-error)[^>]*>\s*([^<]+)")
"""Keycloak's message on a page that did not sign in (wrong password, an expired session)."""

pytestmark = [
    pytest.mark.keycloak,
    pytest.mark.skipif(not KEYCLOAK_URL, reason="TEMPA_TEST_KEYCLOAK_URL is not set"),
]


def provider(secret: str = CLIENT_SECRET) -> GenericOidcProvider:
    return GenericOidcProvider(
        issuer=ISSUER,
        client_id=CLIENT_ID,
        client_secret=secret,
        label="Keycloak",
        claims=ClaimMapping(groups="groups"),
    )


def keycloak_code(authorize_url: str, username: str, password: str) -> str:
    """Sign in on Keycloak's login page like a browser; the code from its redirect back to Tempa."""
    with httpx.Client(follow_redirects=False, timeout=30) as browser:
        page = browser.get(authorize_url)
        assert page.status_code == 200, page.text[:500]
        form = LOGIN_FORM.search(page.text)
        assert form is not None, "Keycloak showed no login form"
        # Keycloak's session cookies are Secure (SameSite=None); a browser sends them to localhost over http,
        # Python's cookie jar does not, so they go along by hand.
        cookie = "; ".join(f"{name}={value}" for name, value in page.cookies.items())
        answer = browser.post(
            html.unescape(form.group(1)),
            data={"username": username, "password": password, "credentialId": ""},
            headers={"cookie": cookie},
        )
    assert answer.status_code == 302, FEEDBACK.findall(answer.text) or answer.text[-1500:]
    location = answer.headers["location"]
    assert location.startswith(REDIRECT), location
    return parse_qs(urlparse(location).query)["code"][0]


def sign_in(username: str, password: str, *, oidc: GenericOidcProvider | None = None) -> ProviderIdentity:
    oidc = oidc or provider()
    verifier, challenge = pkce_pair()
    nonce = secrets.token_urlsafe(16)
    url = oidc.authorize_url(redirect_uri=REDIRECT, state="st-1", nonce=nonce, code_challenge=challenge)
    code = keycloak_code(url, username, password)
    return oidc.exchange(code=code, redirect_uri=REDIRECT, code_verifier=verifier, nonce=nonce)


def test_a_keycloak_user_signs_in_with_email_name_and_groups() -> None:
    identity = sign_in("ann", "ann-password-1")
    assert identity.provider == "oidc"
    assert identity.email == "ann@example.com" and identity.email_verified is True
    assert identity.name == "Ann Example"
    assert identity.groups == ("developers",)
    assert identity.subject and identity.subject != "ann"  # Keycloak's user id, not the user name


def test_an_unverified_address_and_no_groups_stay_so() -> None:
    identity = sign_in("bob", "bob-password-1")
    assert identity.email == "bob@example.com" and identity.email_verified is False
    assert identity.groups == ()


def test_a_wrong_client_secret_is_refused_at_the_token_endpoint() -> None:
    with pytest.raises(ProviderError, match="code exchange failed"):
        sign_in("ann", "ann-password-1", oidc=provider("not-the-secret"))


def test_a_wrong_pkce_verifier_is_refused() -> None:
    oidc = provider()
    _, challenge = pkce_pair()
    url = oidc.authorize_url(redirect_uri=REDIRECT, state="st-1", nonce="n-1", code_challenge=challenge)
    code = keycloak_code(url, "ann", "ann-password-1")
    with pytest.raises(ProviderError, match="code exchange failed"):
        oidc.exchange(code=code, redirect_uri=REDIRECT, code_verifier=pkce_pair()[0], nonce="n-1")


def test_another_sign_ins_nonce_is_refused() -> None:
    oidc = provider()
    verifier, challenge = pkce_pair()
    url = oidc.authorize_url(redirect_uri=REDIRECT, state="st-1", nonce="n-1", code_challenge=challenge)
    code = keycloak_code(url, "ann", "ann-password-1")
    with pytest.raises(ProviderError, match="nonce"):
        oidc.exchange(code=code, redirect_uri=REDIRECT, code_verifier=verifier, nonce="n-2")
