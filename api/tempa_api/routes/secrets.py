"""The tenant's encrypted secrets (TEMPA-053): list metadata, set, delete, and generate an SSH deploy key.

For the tenant's platform owners (`tenant.secrets` on the tenant node), in their own tenant only (the session
is bound to it). Values are write-only: no response ever contains one (except a generated webhook secret, in
the one answer that generates it, TEMPA-081), and the audit log names the secret, not its value. Validation
errors are this module's own messages (never FastAPI's, which echo the input).
"""

import secrets
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from tempa_api import audit
from tempa_api.auth.deps import PrincipalDep, check
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.secret_store import KekProvider, describe, kek_provider
from tempa_api.services import tenant_secrets as ts
from tempa_api.services.profiles import mcp_endpoint_url
from tempa_api.services.tenant_secrets import SecretError
from tempa_api.tenancy import home_tenant

router = APIRouter(prefix="/v1/tenant/secrets", tags=["admin"])


def get_kek(settings: SettingsDep) -> KekProvider | None:
    """The KEK provider, or None while the store is off (tempa-api refuses to start with a malformed KEK)."""
    return kek_provider(settings)


KekDep = Annotated[KekProvider | None, Depends(get_kek)]


def secrets_owner(principal: PrincipalDep) -> Principal:
    """A platform owner of the tenant: `tenant.secrets` on the tenant node itself."""
    check(principal, Permission.TENANT_SECRETS, (principal.tenant_id,))
    return principal


SecretsOwner = Annotated[Principal, Depends(secrets_owner)]


class SecretValue(BaseModel):
    """`PUT /v1/tenant/secrets/{name}`: `value` for a token, key or webhook secret; `headers` for an
    `mcp_credential:<endpoint>`."""

    model_config = ConfigDict(extra="forbid")

    value: SecretStr | None = None
    headers: dict[str, SecretStr] | None = None
    origin: str | None = Field(default=None, max_length=300)
    """For an `mcp_credential`: the https origin it may be sent to (TEMPA-220); left out, the origin of the
    endpoint's url as it is now."""


def fail(exc: SecretError) -> NoReturn:
    raise HTTPException(exc.status, str(exc)) from None


async def _body(request: Request) -> SecretValue:
    """The body, validated without ever echoing it (FastAPI's 422 would include the input)."""
    try:
        return SecretValue.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(
            422,
            'the body is {"value": "…"} or {"headers": {"Name": "…"}, "origin": "https://…"}, nothing else',
        ) from None


def _environment(settings: Settings, tenant_id: str) -> list[str]:
    """For the home tenant: which secrets the installation's environment provides as the fallback."""
    if tenant_id != home_tenant(settings):
        return []
    names = []
    if settings.github_token:
        names.append("git_token")
    if settings.github_webhook_secret:
        names.append("webhook_secret")
    names += [f"mcp_credential:{endpoint}" for endpoint in sorted(settings.mcp_credentials)]
    return names


@router.get("")
def list_secrets(
    principal: SecretsOwner, session: SessionDep, settings: SettingsDep, kek: KekDep
) -> dict[str, Any]:
    """The tenant's secrets, metadata only, and whether the store is on."""
    active = kek.active_id if kek else None
    return {
        "store": dict(describe(kek)),
        "secrets": [ts.metadata_json(r, active) for r in ts.list_secrets(session, principal.tenant_id)],
        # Home tenant: the installation's environment variables used where the tenant has no secret.
        "environment_fallback": _environment(settings, principal.tenant_id),
    }


def _record(
    session: SessionDep, principal: Principal, action: audit.Action, name: str, **details: Any
) -> None:
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=action,
        target=name,
        details={"name": name, "kind": ts.kind_of(name), **details},
    )


@router.put("/{name}")
async def set_secret(
    name: str,
    principal: SecretsOwner,
    session: SessionDep,
    settings: SettingsDep,
    kek: KekDep,
    body: Annotated[SecretValue, Depends(_body)],
) -> dict[str, Any]:
    """Store or replace a secret (write-only: the answer is its metadata). 503 while the store is off. An
    `mcp_credential:<endpoint>` is bound to `origin` (default: the endpoint's url now), and only ever handed
    out for that address (TEMPA-220)."""
    try:
        if kek is None:
            raise ts.StoreDisabled(ts.DISABLED)
        headers = {k: v.get_secret_value() for k, v in body.headers.items()} if body.headers else None
        value = body.value.get_secret_value() if body.value is not None else None
        origin = body.origin
        if origin is None and ts.kind_of(ts.check_name(name)) == "mcp_credential":
            origin = mcp_endpoint_url(session, settings, principal.tenant_id, name.split(":", 1)[1])
        prepared = ts.prepare(name, value, headers, origin)
        row, replaced = ts.put(session, kek, principal.tenant_id, name, prepared, principal.actor)
    except SecretError as exc:
        fail(exc)
    _record(session, principal, audit.Action.SECRET_SET, name, replaced=replaced)
    session.commit()
    return {"secret": ts.metadata_json(row, kek.active_id)}


@router.post("/{name}/generate")
def generate_secret(
    name: str, principal: SecretsOwner, session: SessionDep, kek: KekDep, response: Response
) -> dict[str, Any]:
    """Generate a secret, replacing one by that name:

    - `git_ssh_key`: an Ed25519 key pair. The private key stays encrypted in Tempa; the answer holds only the
      public key, to add as a read-only deploy key.
    - `webhook_secret` (TEMPA-081): 32 random bytes for the push webhooks. The answer's `value` is the one
      time it is ever shown: paste it into the Git host's webhook now (a lost one is generated again)."""
    shown: str | None = None
    try:
        if kek is None:
            raise ts.StoreDisabled(ts.DISABLED)
        if name == "webhook_secret":
            shown = secrets.token_urlsafe(32)
            prepared = ts.prepare(name, shown, None)
        else:
            prepared = ts.generate_ssh_key(name, principal.tenant_id)
        row, replaced = ts.put(session, kek, principal.tenant_id, name, prepared, principal.actor)
    except SecretError as exc:
        fail(exc)
    _record(
        session, principal, audit.Action.SECRET_GENERATE, name, replaced=replaced, fingerprint=row.fingerprint
    )
    session.commit()
    answer: dict[str, Any] = {"secret": ts.metadata_json(row, kek.active_id)}
    if shown is not None:
        answer["value"] = shown
        response.headers["Cache-Control"] = "no-store"
    return answer


@router.delete("/{name}")
def delete_secret(name: str, principal: SecretsOwner, session: SessionDep, kek: KekDep) -> dict[str, Any]:
    """Delete a secret. For the home tenant the environment's value applies again, where there is one."""
    try:
        ts.delete(session, kek, principal.tenant_id, name)
    except SecretError as exc:
        fail(exc)
    _record(session, principal, audit.Action.SECRET_DELETE, name)
    session.commit()
    return {"deleted": name}
