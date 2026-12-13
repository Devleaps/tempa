"""Salted per-tenant pseudonyms for personal attributes.

Each tenant gets its own salt, derived from one master secret, so the same e-mail address hashes differently
in two tenants and nobody can look a value up without the secret. Values are normalised (trimmed, lower
case) so `Jane@Example.com` and `jane@example.com` give the same pseudonym.
"""

import hashlib
import hmac

PSEUDONYM_HEX_LENGTH = 32
"""128 bits: short enough for compact rows, far beyond any collision risk at our scale."""


def tenant_salt(secret: str, tenant: str) -> bytes:
    return hmac.new(secret.encode(), b"tempa-telemetry-pseudonym:" + tenant.encode(), hashlib.sha256).digest()


def pseudonymise(salt: bytes, value: str) -> str:
    normalised = value.strip().lower().encode()
    return hmac.new(salt, normalised, hashlib.sha256).hexdigest()[:PSEUDONYM_HEX_LENGTH]
