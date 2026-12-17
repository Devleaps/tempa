"""Short-lived OTLP bearer tokens.

tempa-api issues a token per device (HS256 JWT) whose claims carry everything the ingest path stamps onto
the telemetry: tenant, node, team, profile version, device, user and the opt-in flags. Ingest only checks
the signature and the claims, so it needs no database round trip per export. See docs/telemetry.md for the
contract the CLI follows.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ALGORITHM = "HS256"
AUDIENCE = "tempa-otlp"
MAX_LIFETIME = timedelta(hours=24)
LEEWAY = timedelta(seconds=60)

DEFAULT_EVENT_RETENTION_DAYS = 90
DEFAULT_AGGREGATE_RETENTION_DAYS = 396
"""Thirteen months."""


class InvalidTokenError(Exception):
    """The bearer token is missing, malformed, expired or not ours."""


class Retention(BaseModel):
    """Retention in days, from the tenant settings (`telemetry.retention`)."""

    model_config = ConfigDict(extra="ignore")

    events_days: int = Field(DEFAULT_EVENT_RETENTION_DAYS, ge=1, le=3650)
    aggregates_days: int = Field(DEFAULT_AGGREGATE_RETENTION_DAYS, ge=1, le=3650)


class TelemetryClaims(BaseModel):
    """What a token asserts about the device that sends telemetry."""

    model_config = ConfigDict(extra="ignore")

    sub: str = Field(min_length=1)
    """Device id. Overrides whatever `tempa.device` the client put in its resource attributes."""
    tenant: str = Field(min_length=1)
    user: str = Field(min_length=1)
    """Tempa user id. Only its pseudonym reaches the telemetry store."""
    node: str = Field(min_length=1)
    """Key of the node the device's profile resolved to, for example team-platform."""
    node_path: str | None = None
    team: str | None = None
    """Key of the nearest team node, if the node is or sits below one."""
    profile_version: str | None = None
    content: bool = False
    """The repo's profile opted in to prompts or tool details: `prompts or tool_details`, for the collector's
    backstop. Ingest decides on the two claims below; a token with only this one keeps no content (#590)."""
    prompts: bool = False
    """The repo's profile turned on `log_prompts`: prompt and conversation text may be kept."""
    tool_details: bool = False
    """The repo's profile turned on `log_tool_details`: tool arguments, commands and output may be kept."""
    retention: Retention = Retention()
    work_board: Literal["team", "named"] = "team"
    """Whether the work board may show this user by name (TEMPA-035); stamped on every row."""
    ingest_per_minute: int | None = Field(None, ge=0)
    """The tenant's ingest quota override (`telemetry.ingest_per_minute`); unset: the installation default."""


def mint(
    claims: TelemetryClaims,
    *,
    secret: str,
    issuer: str,
    ttl: timedelta = timedelta(hours=1),
    now: datetime | None = None,
) -> str:
    if ttl > MAX_LIFETIME:
        raise ValueError(f"token lifetime is capped at {MAX_LIFETIME}")
    issued = now or datetime.now(UTC)
    payload: dict[str, Any] = claims.model_dump(exclude_none=True)
    payload |= {"iss": issuer, "aud": AUDIENCE, "iat": issued, "exp": issued + ttl}
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def verify(token: str, *, secret: str, issuer: str) -> TelemetryClaims:
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=issuer,
            leeway=LEEWAY,
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(str(exc)) from exc
    if payload["exp"] - payload["iat"] > MAX_LIFETIME.total_seconds():
        raise InvalidTokenError("token lifetime exceeds the maximum")
    try:
        return TelemetryClaims.model_validate(payload)
    except ValidationError as exc:
        raise InvalidTokenError("token claims are invalid") from exc
