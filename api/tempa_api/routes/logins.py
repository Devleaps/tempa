"""The signed-in person's own logins (TEMPA-212): list them, add one, remove one.

A sign-in never links a new login to an existing account by its e-mail (`services/accounts.py`). Instead the
person, signed in with a login they already have, adds another:

1. `POST /v1/me/logins/start` `{"provider"}` answers a signed link request (`link`, 10 minutes) for the
   account, user and tenant of this sign-in. tempa-web sends the browser to
   `/v1/auth/<provider>/start?link=<link>` (Microsoft: `/v1/auth/entra/start?link=`).
2. The provider's sign-in runs as usual (state in the browser's sign-in cookie); its callback shows a
   confirmation page: *"Add <Provider> login <address> to the Tempa account of <account>?"*.
3. Only a POST from that page (`/v1/auth/link/confirm`, same origin, the sign-in cookie and its one-time
   value) adds the login (`account.login_added`). tempa-web's *Your logins* page then lists it.

Not for a device token or a config token: adding a login is a browser action. The e-mail sign-in is not
offered here: it signs in with an address, and a new address is a new account.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from tempa_api import audit
from tempa_api.auth.deps import MCP_CHANNELS, PrincipalDep
from tempa_api.auth.oidc import CodeExchanger
from tempa_api.auth.principal import Principal
from tempa_api.auth.providers import LoginProvider
from tempa_api.auth.user_tokens import LinkRequest, encode_link_request
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Identity
from tempa_api.routes.device import ExchangerDep
from tempa_api.routes.signin import LoginProvidersDep
from tempa_api.services.accounts import LoginError, logins_of, remove_login

router = APIRouter(prefix="/v1/me/logins", tags=["account"])


class LinkStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Annotated[str, Field(min_length=1, max_length=32)]


def _browser(principal: Principal) -> uuid.UUID:
    """The account of a browser sign-in; 403 for a device or config token and for the MCP server's calls,
    which never manage the ways a person signs in."""
    mcp = audit.current_channel.get() in MCP_CHANNELS
    if mcp or principal.via != "entra" or principal.account_id is None:
        raise HTTPException(403, "Manage your logins in Tempa in your browser.")
    return principal.account_id


def addable(logins: dict[str, LoginProvider], exchanger: CodeExchanger | None) -> list[dict[str, str]]:
    """The logins this installation can add: Microsoft when tempa-api runs its sign-in, Google, GitHub."""
    offered = [{"id": "entra", "name": "Microsoft"}] if exchanger is not None else []
    return offered + [{"id": p.name, "name": p.label} for p in logins.values()]


def login_json(identity: Identity) -> dict[str, Any]:
    return {
        "id": str(identity.id),
        "provider": identity.provider,
        "email": identity.email,
        "email_verified": identity.email_verified,
        "last_login_at": identity.last_login_at.isoformat() if identity.last_login_at else None,
        "added_at": identity.created_at.isoformat() if identity.created_at else None,
    }


@router.get("")
def list_logins(
    principal: PrincipalDep, session: SessionDep, logins: LoginProvidersDep, exchanger: ExchangerDep
) -> dict[str, Any]:
    """The logins of the signed-in person's account (provider, address, last use; no subjects), and the
    providers a login can be added with."""
    account = _browser(principal)
    return {
        "logins": [login_json(i) for i in logins_of(session, account)],
        "addable": addable(logins, exchanger),
    }


@router.post("/start")
def start_link(
    body: LinkStart,
    principal: PrincipalDep,
    settings: SettingsDep,
    logins: LoginProvidersDep,
    exchanger: ExchangerDep,
) -> dict[str, Any]:
    """A link request for adding a `provider` login (Microsoft `entra`, `google`, `github`, as configured)."""
    account = _browser(principal)
    offered = {p["id"] for p in addable(logins, exchanger)}
    if body.provider not in offered:
        raise HTTPException(400, f"{body.provider} is not a login this installation offers to add")
    link = encode_link_request(
        settings, LinkRequest(str(account), str(principal.user_id), principal.tenant_id)
    )
    return {"provider": body.provider, "link": link, "path": f"/v1/auth/{body.provider}/start?link={link}"}


@router.delete("/{login_id}")
def delete_login(login_id: uuid.UUID, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """Remove one of the person's logins (`account.login_removed`); never the last one (409)."""
    account = _browser(principal)
    try:
        removed = remove_login(session, account, login_id)
    except LoginError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.ACCOUNT_LOGIN_REMOVED,
        target=str(account),
        details={"provider": removed.provider},
    )
    session.commit()
    return {"removed": str(login_id)}
