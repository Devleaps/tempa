"""Config tokens for CI (TEMPA-083): the narrowest credential a pipeline needs to validate, diff and push a
tenant's config from any Git host (`tempa config push`).

- **Tenant-scoped**: the token names its tenant (`tct_<tenant>.<secret>`), and its row is looked up in a
  session bound to that tenant (row-level security): it never works anywhere else.
- **config only**: its principal holds the `config_token` role on the tenant node, which grants `config.read`,
  `config.edit` and `config.publish` and nothing else (`principal.TOKEN_ROLES`); no person can hold that role.
- **Revocable and expiring**: at most `MAX_DAYS` days; revoking applies to the next request.
- **Audited**: `config_token.create` and `config_token.revoke`; everything it does is audited with the actor
  `config-token:<name>`.
- Only the token's SHA-256 is stored. It is shown once, to the platform owner who makes it.
"""

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.principal import CONFIG_TOKEN_ROLE, Binding, Principal
from tempa_api.db.models import ConfigToken

PREFIX = "tct_"
MAX_DAYS = 365
DEFAULT_DAYS = 90
MAX_TOKENS = 50
"""Live tokens per tenant."""
TOKEN = re.compile(r"^tct_([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.([A-Za-z0-9_-]{32,64})$")
NAME = r"^[a-z0-9][a-z0-9._-]{0,63}$"


class TokenError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class NewToken(BaseModel):
    """`POST /v1/tenant/config-tokens`."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME, description="What the token is for, for example gitlab-ci")
    expires_in_days: int = Field(DEFAULT_DAYS, ge=1, le=MAX_DAYS)


@dataclass(frozen=True)
class Created:
    row: ConfigToken
    token: str


def is_config_token(token: str) -> bool:
    return token.startswith(PREFIX)


def tenant_of(token: str) -> str | None:
    """The tenant a token names, or None when it is not a well-formed config token."""
    match = TOKEN.match(token)
    return match.group(1) if match else None


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def create(session: Session, tenant_id: str, body: NewToken, actor: str) -> Created:
    """A new token for the tenant (the session is bound to it). Audited; the caller commits."""
    live = session.scalars(
        select(ConfigToken.id).where(ConfigToken.tenant_id == tenant_id, ConfigToken.revoked_at.is_(None))
    ).all()
    if len(live) >= MAX_TOKENS:
        raise TokenError(409, f"a tenant has at most {MAX_TOKENS} config tokens: revoke one first")
    token = f"{PREFIX}{tenant_id}.{secrets.token_urlsafe(32)}"
    row = ConfigToken(
        tenant_id=tenant_id,
        name=body.name,
        token_hash=digest(token),
        prefix=token[: len(PREFIX) + len(tenant_id) + 5],
        created_by=actor,
        expires_at=_now() + timedelta(days=body.expires_in_days),
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise TokenError(409, f"a config token named {body.name!r} exists already: revoke it first") from None
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_TOKEN_CREATE,
        target=body.name,
        details={"token": str(row.id), "expires_at": row.expires_at.isoformat()},
    )
    return Created(row, token)


def listed(session: Session, tenant_id: str) -> list[ConfigToken]:
    return list(
        session.scalars(
            select(ConfigToken)
            .where(ConfigToken.tenant_id == tenant_id)
            .order_by(ConfigToken.created_at.desc())
        )
    )


def revoke(session: Session, tenant_id: str, token_id: str, actor: str) -> ConfigToken:
    """Revoke a token (once); audited. The caller commits."""
    try:
        key = uuid.UUID(token_id)
    except ValueError:
        raise TokenError(404, "no such config token") from None
    row = session.get(ConfigToken, key)
    if row is None or row.tenant_id != tenant_id:
        raise TokenError(404, "no such config token")
    if row.revoked_at is not None:
        raise TokenError(409, "this config token is revoked already")
    row.revoked_at, row.revoked_by = _now(), actor
    audit.record(
        session,
        tenant_id=tenant_id,
        actor=actor,
        action=audit.Action.CONFIG_TOKEN_REVOKE,
        target=row.name,
        details={"token": str(row.id)},
    )
    return row


def principal(session: Session, tenant_id: str, token: str) -> Principal:
    """The principal of a config token, in a session bound to `tenant_id` (the token's own). TokenError (401)
    for an unknown, revoked or expired token: the same message, so it tells nothing about which."""
    row = session.scalar(select(ConfigToken).where(ConfigToken.token_hash == digest(token)))
    now = _now()
    if row is None or row.tenant_id != tenant_id or row.revoked_at is not None or row.expires_at <= now:
        raise TokenError(401, "invalid config token: unknown, revoked or expired")
    if row.last_used_at is None or now - row.last_used_at > timedelta(minutes=1):
        row.last_used_at = now
    return Principal(
        user_id=row.id,
        tenant_id=tenant_id,
        email=f"config-token:{row.name}",
        name=row.name,
        bindings=(Binding((tenant_id,), CONFIG_TOKEN_ROLE),),
        via="config_token",
        signin_tenant=tenant_id,
        login_provider="config_token",
    )


def token_json(row: ConfigToken) -> dict[str, Any]:
    """A token's metadata: never the token or its hash."""
    now = _now()
    state = "revoked" if row.revoked_at else "expired" if row.expires_at <= now else "active"
    return {
        "id": str(row.id),
        "name": row.name,
        "prefix": row.prefix,
        "state": state,
        "permissions": ["config.read", "config.edit", "config.publish"],
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat(),
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "revoked_by": row.revoked_by,
    }
