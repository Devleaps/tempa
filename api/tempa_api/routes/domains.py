"""The tenant's verified e-mail domains and the join requests they create (TEMPA-065).

Domains are for the tenant's platform owners (`domain.manage` on the tenant node); join requests for whoever
may hand out `developer` on the request's node (`member.write`). The rules live in `services/domains.py`.
"""

import uuid
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tempa_api.auth.deps import PrincipalDep, check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import TenantDomain
from tempa_api.services import domains
from tempa_api.services.memberships import MembershipError

router = APIRouter(prefix="/v1", tags=["admin"])


def txt_lookup(settings: SettingsDep) -> domains.TxtLookup:
    """The DNS lookup the checks use; tests replace it (`app.dependency_overrides`)."""
    return domains.get_txt_lookup(settings)


LookupDep = Annotated[domains.TxtLookup, Depends(txt_lookup)]


class DomainRequest(BaseModel):
    domain: str = Field(min_length=3, max_length=253)


class PolicyRequest(BaseModel):
    """Only the fields given change. `default_node: null` clears it (only with joining off)."""

    join_policy: Literal["off", "join", "approval"] | None = None
    default_node: str | None = Field(None, max_length=128)


def fail(exc: MembershipError) -> NoReturn:
    raise HTTPException(exc.status, exc.detail) from exc


def domain_owner(principal: PrincipalDep) -> Principal:
    """A platform owner of the tenant: `domain.manage` on the tenant node itself."""
    check(principal, Permission.DOMAIN_MANAGE, (principal.tenant_id,))
    return principal


DomainOwner = Annotated[Principal, Depends(domain_owner)]


def _json(session: Session, principal: Principal, row: TenantDomain) -> dict[str, Any]:
    keys = domains.node_keys(session, principal.tenant_id)
    return domains.domain_json(row, keys.get(row.default_node_id) if row.default_node_id else None)


@router.get("/tenant/domains")
def list_domains(principal: DomainOwner, session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """The tenant's e-mail domains: status, the TXT record to publish, join policy and default node."""
    keys = domains.node_keys(session, principal.tenant_id)
    return {
        "domains": [
            domains.domain_json(r, keys.get(r.default_node_id) if r.default_node_id else None)
            for r in domains.list_domains(session, principal.tenant_id)
        ],
        "recheck_hours": settings.domain_recheck_hours,
    }


@router.post("/tenant/domains", status_code=201)
def add_domain(body: DomainRequest, principal: DomainOwner, session: SessionDep) -> dict[str, Any]:
    """Claim a domain: the answer holds the TXT record to publish before verifying. 409 when the tenant has it
    already or another tenant verified it; 422 for a public mail domain or no domain name."""
    try:
        row = domains.add_domain(session, principal, body.domain)
    except MembershipError as exc:
        fail(exc)
    session.commit()
    return {"domain": _json(session, principal, row)}


@router.post("/tenant/domains/{domain}/verify")
def verify_domain(
    domain: str, principal: DomainOwner, session: SessionDep, lookup: LookupDep
) -> dict[str, Any]:
    """Look up the TXT record now. `check.result`: match (verified), mismatch, missing, or error (the lookup
    failed; nothing changes). A verified domain whose record is gone lapses. 409 when another tenant verified
    the domain."""
    try:
        row, outcome = domains.verify_domain(session, principal, lookup, domain)
    except MembershipError as exc:
        fail(exc)
    session.commit()
    return {"domain": _json(session, principal, row), "check": outcome.json()}


@router.patch("/tenant/domains/{domain}")
def set_domain_policy(
    domain: str, body: PolicyRequest, principal: DomainOwner, session: SessionDep
) -> dict[str, Any]:
    """Set what a sign-in with a provider-verified address at the domain does: off, join (developer on the
    default node) or approval (a join request). Joining needs a default node."""
    try:
        row = domains.set_policy(
            session,
            principal,
            domain,
            body.join_policy,
            body.default_node,
            clear_node="default_node" in body.model_fields_set and body.default_node is None,
        )
    except MembershipError as exc:
        fail(exc)
    session.commit()
    return {"domain": _json(session, principal, row)}


@router.delete("/tenant/domains/{domain}")
def remove_domain(domain: str, principal: DomainOwner, session: SessionDep) -> dict[str, Any]:
    """Remove a domain: joining through it stops; roles people got through it stay."""
    try:
        name = domains.remove_domain(session, principal, domain)
    except MembershipError as exc:
        fail(exc)
    session.commit()
    return {"removed": name}


MemberWriter = Annotated[Principal, Depends(require_any(Permission.MEMBER_WRITE))]


@router.get("/join-requests")
def list_join_requests(principal: MemberWriter, session: SessionDep) -> dict[str, Any]:
    """Pending join requests from verified domains that the caller may decide (member.write on the node)."""
    return {"join_requests": domains.pending_requests(session, principal)}


def _decide(
    session: Session, principal: Principal, request_id: uuid.UUID, *, approve: bool
) -> dict[str, Any]:
    try:
        request, node, domain = domains.decide(session, principal, request_id, approve=approve)
    except MembershipError as exc:
        fail(exc)
    session.commit()
    return {"join_request": domains.join_request_json(request, node, domain)}


@router.post("/join-requests/{request_id}/approve")
def approve_join_request(
    request_id: uuid.UUID, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    """Approve: the person gets developer on the request's node, as a role managed in Tempa."""
    return _decide(session, principal, request_id, approve=True)


@router.post("/join-requests/{request_id}/deny")
def deny_join_request(request_id: uuid.UUID, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """Deny: the person stays without a role; a later sign-in does not ask again (invite them instead)."""
    return _decide(session, principal, request_id, approve=False)
