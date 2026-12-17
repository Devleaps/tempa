"""People on a node: roles from the config repo and roles managed in Tempa, and invites (TEMPA-064).

The rules live in `services/memberships.py`; these handlers map them to HTTP. Every write is audited.
"""

import uuid
from typing import Annotated, Any, Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.auth.deps import PrincipalDep, Verifier, authenticate, bearer_token, check
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import Invitation, Tenant, User
from tempa_api.mail import MailTransportDep
from tempa_api.routes.device import ip_limited
from tempa_api.routes.secrets import KekDep
from tempa_api.services import mcp_sign_in
from tempa_api.services import memberships as ms
from tempa_api.services.accounts import has_verified_address
from tempa_api.services.mcp_sign_in_http import OAuthHttpDep

router = APIRouter(prefix="/v1", tags=["admin"])

Role = Literal[
    "platform_owner", "node_admin", "team_lead", "standards_owner", "auditor", "developer", "partner_admin"
]


class GrantRequest(BaseModel):
    """Who gets the role: the e-mail they signed in with, or their user id (from the member list)."""

    email: str | None = Field(None, max_length=254)
    user_id: uuid.UUID | None = None
    role: Role


class InviteRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    role: Role


class PreviewRequest(BaseModel):
    token: str = Field(min_length=8, max_length=256)


class AcceptRequest(BaseModel):
    token: str = Field(min_length=8, max_length=256)
    confirm_mismatch: bool = False
    """The person confirmed accepting an invite sent to another address (TEMPA-222, developer invites)."""


def fail(exc: ms.MembershipError) -> NoReturn:
    raise HTTPException(exc.status, exc.detail) from exc


def _node(session: Session, principal: Principal, node_id: str) -> ms.NodeRef:
    try:
        return ms.find_node(session, principal.tenant_id, node_id)
    except ms.MembershipError as exc:
        fail(exc)


def _is_partner(session: Session, principal: Principal) -> bool:
    return session.scalar(select(Tenant.kind).where(Tenant.id == principal.tenant_id)) == "partner"


def _refuse_partner_role(session: Session, principal: Principal, role: str) -> None:
    """`partner_admin` manages a partner tenant's clients (TEMPA-168): it exists only in a partner tenant."""
    if role == "partner_admin" and not _is_partner(session, principal):
        raise HTTPException(422, "partner_admin exists only in a partner tenant (an operator makes one)")


def _member(session: Session, ref: ms.NodeRef, user: User) -> dict[str, Any]:
    found = ms.members_json(session, ref.node, only=user.id)
    return (
        found[0] if found else {"user_id": str(user.id), "email": user.email, "name": user.name, "roles": []}
    )


@router.get("/nodes/{node_id}/members")
def list_members(node_id: str, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """The people with a role on this node (roles from ancestors are not repeated), each role with its source
    (`config`: an Entra group in the config repo, `manual`: granted in Tempa, `partner`: the tenant's partner
    gave one of its people the role, TEMPA-168), and the pending invites."""
    ref = _node(session, principal, node_id)
    check(principal, Permission.MEMBER_READ, ref.path)
    roles = principal.assignable_roles(ref.path)
    if not _is_partner(session, principal):
        roles = [r for r in roles if r != "partner_admin"]
    return {
        "node": ref.key,
        "path": ".".join(ref.path),
        "members": ms.members_json(session, ref.node),
        "invitations": [ms.invitation_json(i, ref.key) for i in ms.pending_invitations(session, ref.node)],
        "assignable_roles": roles,
    }


@router.get("/nodes/{node_id}/view-as")
def view_as(node_id: str, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """The people whose view of this node's profile the caller may open (TEMPA-273): those with a role on the
    node or on an ancestor whose members the caller may read (never a level outside their part of the tree),
    and those whose default team is the node; each with `via` (the nearest level of their role) and
    `default_node`. Needs `profile.read` and `member.read` on the node."""
    ref = _node(session, principal, node_id)
    check(principal, Permission.PROFILE_READ, ref.path)
    check(principal, Permission.MEMBER_READ, ref.path)
    levels = tuple(
        key
        for depth, key in enumerate(ref.path)
        if principal.can(Permission.MEMBER_READ, ref.path[: depth + 1])
    )
    people, truncated = ms.view_as_people(session, ref, levels)
    return {"node": ref.key, "people": people, "truncated": truncated}


@router.post("/nodes/{node_id}/members")
def grant_role(
    node_id: str, body: GrantRequest, principal: PrincipalDep, session: SessionDep
) -> dict[str, Any]:
    """Grant a role on the node to someone who has signed in to the tenant before (otherwise: invite them).
    Idempotent: `changed` is false when they already had the role from Tempa."""
    ref = _node(session, principal, node_id)
    _refuse_partner_role(session, principal, body.role)
    try:
        ms.require_assign(principal, body.role, ref.path)
        user = ms.find_user(session, principal.tenant_id, email=body.email, user_id=body.user_id)
        changed = ms.grant(session, principal, ref, user, body.role)
    except ms.MembershipError as exc:
        fail(exc)
    session.commit()
    return {"member": _member(session, ref, user), "changed": changed}


@router.delete("/nodes/{node_id}/members/{user_id}/roles/{role}")
def revoke_role(
    node_id: str,
    user_id: uuid.UUID,
    role: Role,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    kek: KekDep,
    http: OAuthHttpDep,
    source: Annotated[Literal["manual", "partner"], Query()] = "manual",
) -> dict[str, Any]:
    """Revoke a role granted in Tempa (`source=manual`, the default) or one the tenant's partner gave one of
    its people (`source=partner`, TEMPA-168; audited in the partner tenant too). A role from the config repo
    answers 409: the Entra sync owns it. The person's last role gone, their sign-ins to MCP servers end too
    (TEMPA-283)."""
    ref = _node(session, principal, node_id)
    try:
        ms.require_assign(principal, role, ref.path)
        user = ms.find_user(session, principal.tenant_id, email=None, user_id=user_id)
        ms.revoke(session, principal, ref, user, role, source)
    except ms.MembershipError as exc:
        fail(exc)
    mcp_sign_in.forget_if_left(session, kek, http, user, principal.actor)
    session.commit()
    if source == "partner":
        providers.active().extras.after_partner_role_revoke(
            settings, principal.tenant_id, principal.actor, user.email, ref.key, role
        )
    return {"member": _member(session, ref, user), "revoked": {"role": role, "source": source}}


@router.post("/nodes/{node_id}/invitations", status_code=201)
def invite_member(
    node_id: str,
    body: InviteRequest,
    principal: PrincipalDep,
    session: SessionDep,
    settings: SettingsDep,
    transport: MailTransportDep,
) -> dict[str, Any]:
    """Invite an e-mail address to the node with a role. `accept_url` is the single-use accept link when no
    mail was sent (no transport configured, or it failed): share it with the person yourself. It is shown
    this once; only its hash is stored."""
    ref = _node(session, principal, node_id)
    _refuse_partner_role(session, principal, body.role)
    # The plan's hard mode (TEMPA-075, off by default): no new invites over the developer limit (TEMPA-321:
    # never in Community).
    entitlements = providers.active().entitlements
    refusal = entitlements.limit_refusal(session, settings, principal.tenant_id, "developers")
    if refusal is not None:
        raise HTTPException(409, refusal)
    try:
        invited = ms.invite(session, principal, settings, transport, ref, body.email, body.role)
    except ms.MembershipError as exc:
        fail(exc)
    session.commit()
    return {
        "invitation": ms.invitation_json(invited.invitation, ref.key),
        "delivered": invited.delivered,
        "accept_url": invited.accept_url,
    }


@router.post("/invitations/{invitation_id}/revoke")
def revoke_invite(invitation_id: uuid.UUID, principal: PrincipalDep, session: SessionDep) -> dict[str, Any]:
    """Withdraw a pending invite; its link stops working."""
    try:
        ref = ms.revoke_invitation(session, principal, invitation_id)
        invitation = session.get(Invitation, invitation_id)
    except ms.MembershipError as exc:
        fail(exc)
    session.commit()
    assert invitation is not None
    return {"invitation": ms.invitation_json(invitation, ref.key)}


@router.post("/invitations/preview", dependencies=[Depends(ip_limited("signin"))])
def preview_invite(body: PreviewRequest, session: SessionDep) -> dict[str, Any]:
    """What an invite is for, before anyone accepts it (TEMPA-222): the organisation, who invited, the role
    and node, the address it was sent to and until when. The token is the proof of having received the invite,
    as for accepting: no sign-in needed, so the invite page shows it before the sign-in too. 404 for an
    unknown token, 410 for a used, withdrawn or expired one. Rate limited per client address."""
    try:
        preview = ms.preview_invitation(session, body.token)
    except ms.MembershipError as exc:
        fail(exc)
    return {"invitation": preview.json()}


@router.post("/invitations/accept")
def accept_invite(
    body: AcceptRequest, request: Request, settings: SettingsDep, session: SessionDep, verifier: Verifier
) -> dict[str, Any]:
    """Accept an invite with its token (the accept link), as the signed-in person: they get the role.

    The token selects the tenant (TEMPA-066): someone signed in through another tenant's directory joins the
    invite's tenant, their user there is created or linked to their account. The answer names the tenant; the
    caller decides whether to switch to it (tempa-web asks the person, TEMPA-222).

    The invited address (TEMPA-222): accepted at once when it is this sign-in's address, or one of the
    person's logins has it verified. Otherwise a developer invite needs `confirm_mismatch: true` (409
    without it), and a higher role is refused (403): only the invited address may accept it, so the person
    asks the inviter for an invite to their own address."""
    bearer_token(request)  # no token, no lookup
    try:
        preview = ms.preview_invitation(session, body.token)
    except ms.MembershipError as exc:
        fail(exc)
    principal = authenticate(
        request,
        settings,
        session,
        verifier,
        tenant=preview.tenant_id,
        join=True,
        allow_pending=True,  # accepting the invite is what admits someone not admitted yet (TEMPA-216)
    )
    user = session.get(User, principal.user_id)
    if user is None:
        raise HTTPException(401, "unknown user")
    try:
        # The invited address: this sign-in's own (as an Entra login's, which no provider verifies), or a
        # provider-verified login of the person's account.
        verified = principal.email.strip().lower() == preview.email or has_verified_address(
            session, principal.account_id, preview.email
        )
        ms.check_address(preview, verified, principal.email, confirmed=body.confirm_mismatch)
        accepted = ms.accept_token(session, user, body.token)
    except ms.MembershipError as exc:
        fail(exc)
    session.commit()
    return {
        "accepted": accepted.json(),
        "tenant": principal.tenant_id,
        "organisation": preview.organisation,
        "address_matched": verified,
    }
