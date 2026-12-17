"""Device-bound tokens for the CLI: a short-lived signed access token and a rotating refresh token."""

import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any

import jwt

from tempa_api.config import Settings

AUDIENCE = "tempa"
TOKEN_TYPE = "device"


class InvalidDeviceToken(Exception):
    pass


@dataclass(frozen=True)
class DeviceTokenClaims:
    user_id: uuid.UUID
    device_id: uuid.UUID
    tenant_id: str
    expires_at: int


def _secret(settings: Settings) -> str:
    if not settings.token_secret:
        raise InvalidDeviceToken("TEMPA_TOKEN_SECRET is not configured")
    return settings.token_secret


def issuer(settings: Settings) -> str:
    return settings.public_url.rstrip("/")


def issue_access_token(
    settings: Settings, *, user_id: uuid.UUID, device_id: uuid.UUID, tenant_id: str
) -> str:
    now = int(time.time())
    claims = {
        "iss": issuer(settings),
        "aud": AUDIENCE,
        "typ": TOKEN_TYPE,
        "sub": str(user_id),
        "dev": str(device_id),
        "tid": tenant_id,
        "iat": now,
        "exp": now + settings.access_token_ttl_seconds,
    }
    return jwt.encode(claims, _secret(settings), algorithm="HS256")


def is_device_token(settings: Settings, token: str) -> bool:
    try:
        claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return False
    return bool(claims.get("iss") == issuer(settings) and claims.get("typ") == TOKEN_TYPE)


def verify_access_token(settings: Settings, token: str) -> DeviceTokenClaims:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            _secret(settings),
            algorithms=["HS256"],
            audience=AUDIENCE,
            issuer=issuer(settings),
            options={"require": ["exp", "sub", "dev", "tid"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidDeviceToken(str(exc)) from exc
    return DeviceTokenClaims(
        user_id=uuid.UUID(claims["sub"]),
        device_id=uuid.UUID(claims["dev"]),
        tenant_id=str(claims["tid"]),
        expires_at=int(claims["exp"]),
    )


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_secret(prefix: str) -> tuple[str, str]:
    """A random opaque secret and the hash to store."""
    raw = f"{prefix}_{secrets.token_urlsafe(32)}"
    return raw, hash_secret(raw)


_USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"  # no vowels, no look-alikes


def new_user_code() -> str:
    chars = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(8))
    return f"{chars[:4]}-{chars[4:]}"


def normalize_user_code(value: str) -> str:
    chars = "".join(c for c in value.upper() if c.isalnum())
    return f"{chars[:4]}-{chars[4:]}" if len(chars) == 8 else value.strip().upper()
