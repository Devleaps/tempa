"""Entra ID sign-in (authorization code flow with PKCE) for the device verification page."""

import base64
import hashlib
import secrets
from typing import Protocol
from urllib.parse import urlencode

import httpx
import jwt

from tempa_api.auth.entra import EntraClaims, EntraVerifier, InvalidToken


class CodeExchanger(Protocol):
    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str: ...

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims: ...


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


ENTRA_LOGIN = "https://login.microsoftonline.com"
"""Where Microsoft sign-ins go (also allowed as a form target by the Content-Security-Policy, TEMPA-175)."""

MULTI_TENANT_AUTHORITY = "organizations"
"""The authority for Microsoft sign-in from any organisation (TEMPA-061): every work or school directory, no
personal Microsoft accounts."""


class EntraOidc:
    def __init__(
        self, tenant_id: str, client_id: str, client_secret: str, *, multi_tenant: bool = False
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        authority = MULTI_TENANT_AUTHORITY if multi_tenant else tenant_id
        base = f"{ENTRA_LOGIN}/{authority}/oauth2/v2.0"
        self.authorize_endpoint = f"{base}/authorize"
        self.token_endpoint = f"{base}/token"
        # ID tokens are issued to our own client id, by the signing-in person's own directory.
        self.verifier = EntraVerifier(tenant_id, [client_id], multi_tenant=multi_tenant)

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str) -> str:
        query = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "response_mode": "query",
            "scope": "openid profile email",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        return f"{self.authorize_endpoint}?{urlencode(query)}"

    def exchange(self, *, code: str, redirect_uri: str, code_verifier: str, nonce: str) -> EntraClaims:
        response = httpx.post(
            self.token_endpoint,
            data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            },
            timeout=15,
        )
        if response.status_code != 200:
            raise InvalidToken(f"Entra token exchange failed: {response.text[:200]}")
        id_token = response.json().get("id_token")
        if not id_token:
            raise InvalidToken("Entra returned no id_token")
        claims = self.verifier.verify(id_token)
        if jwt.decode(id_token, options={"verify_signature": False}).get("nonce") != nonce:
            raise InvalidToken("nonce mismatch")
        return claims
