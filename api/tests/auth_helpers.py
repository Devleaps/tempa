"""Test Entra tokens: a local RSA key stands in for the tenant's JWKS."""

import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from tempa_api.auth.entra import EntraClaims, EntraVerifier, InvalidToken

ENTRA_TENANT = "11111111-2222-3333-4444-555555555555"
AUDIENCE = "api://tempa-test"
PROD_KEK = "A" * 43 + "="
"""A key-encryption key (32 zero bytes) for Settings on a production host, which needs one (TEMPA-235)."""
PROD_HOST = "tempa.example.com"
"""A production host for Settings: it is in `production_hosts` only when a test puts it there (no default)."""

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class _SigningKey:
    key: Any


class FakeKeys:
    def get_signing_key_from_jwt(self, token: str) -> _SigningKey:
        return _SigningKey(_KEY.public_key())


def verifier() -> EntraVerifier:
    return EntraVerifier(ENTRA_TENANT, [AUDIENCE], keys=FakeKeys())


def multi_tenant_verifier() -> EntraVerifier:
    """The verifier with Microsoft sign-in for any organisation on (TEMPA-061)."""
    return EntraVerifier(ENTRA_TENANT, [AUDIENCE], keys=FakeKeys(), multi_tenant=True)


def entra_token(
    email: str,
    groups: list[str] | None = None,
    *,
    oid: str | None = None,
    audience: str = AUDIENCE,
    tenant: str = ENTRA_TENANT,
    expires_in: int = 3600,
    key: Any = None,
    issuer: str | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """An Entra access token from directory `tenant`. `issuer` overrides the v2.0 issuer of that directory;
    `extra` adds or replaces claims (for example `xms_edov` and `email`, TEMPA-061)."""
    now = int(time.time())
    claims = {
        "iss": issuer or f"https://login.microsoftonline.com/{tenant}/v2.0",
        "aud": audience,
        "tid": tenant,
        "oid": oid or str(uuid.uuid5(uuid.NAMESPACE_DNS, email)),
        "preferred_username": email,
        "name": email.split("@")[0].title(),
        "groups": groups or [],
        "iat": now,
        "nbf": now,
        "exp": now + expires_in,
    } | (extra or {})
    return jwt.encode(claims, key or _KEY, algorithm="RS256")


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


_CONFIRM_FIELD = re.compile(r'name="(authorization|token)" value="([^"]*)"')


def confirm_fields(page: str) -> dict[str, str]:
    """The hidden fields of the device confirmation page (TEMPA-211)."""
    fields = dict(_CONFIRM_FIELD.findall(page))
    assert set(fields) == {"authorization", "token"}, page
    return fields


def confirm_device(client: TestClient, page: str, decision: str = "approve") -> Any:
    """Answer the confirmation page a device sign-in ends on (TEMPA-211), in the same browser."""
    assert 'action="/device/confirm"' in page, page
    return client.post("/device/confirm", data=confirm_fields(page) | {"decision": decision})


def confirmed(client: TestClient, page: Any) -> Any:
    """The page after the confirmation (TEMPA-211) when a sign-in ended on it, else the page itself."""
    if page.status_code != 200 or 'action="/device/confirm"' not in page.text:
        return page
    return confirm_device(client, page.text)


ACME_ENTRA_TENANT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
"""The Entra directory of the fictional second tenant `acme` (cross-tenant tests, TEMPA-050)."""


class DirectoriesVerifier:
    """Accepts tokens from several Entra directories, each checked like the real verifier.

    Stands in for multi-directory login (TEMPA-061) so the tenancy mapping can be tested end to end.
    """

    def __init__(self, *directories: str) -> None:
        self.verifiers = {d: EntraVerifier(d, [AUDIENCE], keys=FakeKeys()) for d in directories}

    def verify(self, token: str) -> EntraClaims:
        directory = jwt.decode(token, options={"verify_signature": False}).get("tid", "")
        verifier = self.verifiers.get(directory)
        if verifier is None:
            raise InvalidToken("token is for another Entra tenant")
        return verifier.verify(token)
