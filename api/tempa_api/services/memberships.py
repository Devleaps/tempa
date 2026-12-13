"""Memberships managed in Tempa (TEMPA-064): manual roles on nodes, and invites.

A role on a node comes from one of two sources (`members.source`), and the same role can come from both:

- `config`: an Entra group mapped in the config repo (`groups:` in tenant.yaml or node.yaml). The Entra sync
  at every login owns these rows and replaces only them (`services/users.py`); Tempa never revokes them.
- `manual`: granted in Tempa, by an admin directly or through an accepted invite. Only an admin revokes them;
  the Entra sync never touches them.

**Who may** grant, revoke and invite: `Principal.may_assign(role, path)`: `member.write` on the node (its own
role or one on an ancestor), and only a role whose permissions the caller holds there too. A platform owner
may do anything in the tenant; a node admin works inside their subtree and never hands out (or takes away)
`platform_owner`.

**Invites**: an e-mail address, a node and a role, with a single-use token (only its SHA-256 is stored) that
expires after `TEMPA_INVITATION_TTL_DAYS` (7). It is accepted either

- at sign-in (`services.accounts.sign_in`), when the login's e-mail is one its provider verified and it equals
  the invite's address (an unverified e-mail never accepts anything: fail closed), or
- with the token (the accept link `/invite/<token>`), by whoever presents it after a successful sign-in to the
  invite's tenant: having the token and an account proves the invite was received.

Accepting grants the role as a `manual` membership. Every step is audited (`member.invite`,
`member.invite_accept`, `member.invite_revoke`, `member.grant`, `member.revoke`); tokens never reach the audit
log or the API log (the console mail transport, for development, is the one place the link is written).
"""

import hashlib
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.principal import ROLE_PERMISSIONS, Path, Permission, Principal
from tempa_api.config import Settings
from tempa_api.db.models import Invitation, JoinRequest, Member, Node, Tenant, TenantBranding, User
from tempa_api.db.rls import system_context
from tempa_api.mail import MailError, MailTransport, OutgoingMail
from tempa_api.services import branding
from tempa_api.services.profiles import forget_profiles
from tempa_api.services.tree import node_paths

log = logging.getLogger(__name__)

TOKEN_PREFIX = "tinv_"
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ROLE_LABELS = {
    "platform_owner": "Platform owner",
    "node_admin": "Node admin",
    "team_lead": "Team lead",
    "standards_owner": "Standards owner",
    "auditor": "Auditor",
    "developer": "Developer",
    "partner_admin": "Partner admin",
}


class MembershipError(Exception):
    """A request the rules refuse; `status` is the HTTP status the API answers with."""

    status = 422

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotAllowed(MembershipError):
    status = 403


class NotFound(MembershipError):
    status = 404


class Conflict(MembershipError):
    status = 409


class Gone(MembershipError):
    status = 410


def now() -> datetime:
    return datetime.now(UTC)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def accept_link(settings: Settings, token: str) -> str:
    return f"{settings.web_url.rstrip('/')}/invite/{token}"


def normalise_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or not EMAIL.match(value):
        raise MembershipError(f"{email!r} is not an e-mail address")
    return value


def effective_status(invitation: Invitation, at: datetime | None = None) -> str:
    """The status as callers see it: a pending invite past its expiry is expired."""
    if invitation.status == "pending" and invitation.expires_at <= (at or now()):
        return "expired"
    return invitation.status


# --- reading ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class NodeRef:
    node: Node
    path: Path

    @property
    def key(self) -> str:
        return self.node.key


def find_node(session: Session, tenant_id: str, key: str) -> NodeRef:
    node = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.key == key))
    if node is None:
        raise NotFound("no such node")
    return NodeRef(node, node_paths(session, tenant_id)[node.id])


def find_user(session: Session, tenant_id: str, *, email: str | None, user_id: uuid.UUID | None) -> User:
    """A user of the tenant by id or by e-mail. Someone who never signed in to the tenant has no user yet:
    invite them instead."""
    if user_id is not None:
        user = session.scalar(select(User).where(User.tenant_id == tenant_id, User.id == user_id))
        if user is None:
            raise NotFound("no such user in this tenant")
        return user
    if not email:
        raise MembershipError("give the user's e-mail or user_id")
    address = normalise_email(email)
    users = session.scalars(
        select(User).where(User.tenant_id == tenant_id, func.lower(User.email) == address)
    ).all()
    if not users:
        raise NotFound(f"nobody with {address} has signed in to this tenant yet; invite them instead")
    if len(users) > 1:
        raise Conflict(f"several users have {address}; give the user_id")
    return users[0]


TEMPA_SOURCES = ("manual", "partner")
"""Roles managed in Tempa rather than by the config/Entra sync: granted by the tenant's admins (or an accepted
invite), or by the tenant's partner for one of its own people (TEMPA-168)."""


def manual_nodes(session: Session, user: User) -> set[uuid.UUID]:
    """The nodes on which the user holds a role managed in Tempa (manual or partner)."""
    return set(
        session.scalars(
            select(Member.node_id).where(Member.user_id == user.id, Member.source.in_(TEMPA_SOURCES))
        )
    )


def members_json(session: Session, node: Node, only: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """The people with a role on exactly this node (not inherited from an ancestor), each with every role and
    where it comes from."""
    query = select(Member, User).join(User, User.id == Member.user_id).where(Member.node_id == node.id)
    if only is not None:
        query = query.where(User.id == only)
    people: dict[uuid.UUID, dict[str, Any]] = {}
    order = list(ROLE_PERMISSIONS)
    for member, user in session.execute(query):
        entry = people.setdefault(
            user.id, {"user_id": str(user.id), "email": user.email, "name": user.name, "roles": []}
        )
        entry["roles"].append({"role": member.role, "source": member.source})
    for entry in people.values():
        entry["roles"].sort(key=lambda r: (order.index(r["role"]), r["source"]))
    return sorted(people.values(), key=lambda p: (p["email"], p["user_id"]))


MAX_VIEW_AS = 500
"""At most this many people in a node's "view as" list; `truncated` says when there are more."""


def view_as_people(session: Session, ref: NodeRef, levels: Path) -> tuple[list[dict[str, Any]], bool]:
    """People to view a node's profile as (TEMPA-273): those with a role on one of `levels` (the node and the
    ancestors whose members the caller may read), and those whose default team is the node when it is among
    `levels`. Each with the nearest level they hold a role on (`via`, None for default team only) and their
    default team (`default_node`), so tempa-web can say when the node is not their default team. Sorted by
    e-mail, capped at `MAX_VIEW_AS`."""
    keys = {
        node_id: key
        for node_id, key in session.execute(
            select(Node.id, Node.key).where(Node.tenant_id == ref.node.tenant_id)
        )
    }
    depth = {key: i for i, key in enumerate(ref.path) if key in levels}
    via: dict[uuid.UUID, str | None] = {}
    for user_id, node_id in session.execute(
        select(Member.user_id, Member.node_id).where(
            Member.node_id.in_([i for i, k in keys.items() if k in depth])
        )
    ):
        key = keys[node_id]
        current = via.get(user_id)
        if current is None or depth[key] > depth[current]:
            via[user_id] = key
    if ref.key in levels:
        for user_id in session.scalars(select(User.id).where(User.default_node_id == ref.node.id)):
            via.setdefault(user_id, None)
    users = session.scalars(
        select(User).where(User.id.in_(via)).order_by(User.email, User.id).limit(MAX_VIEW_AS + 1)
    ).all()
    people = [
        {
            "user_id": str(u.id),
            "email": u.email,
            "name": u.name,
            "via": via[u.id],
            "default_node": keys.get(u.default_node_id) if u.default_node_id else None,
        }
        for u in users[:MAX_VIEW_AS]
    ]
    return people, len(users) > MAX_VIEW_AS


def invitation_json(invitation: Invitation, node_key: str, at: datetime | None = None) -> dict[str, Any]:
    return {
        "id": str(invitation.id),
        "email": invitation.email,
        "role": invitation.role,
        "node": node_key,
        "status": effective_status(invitation, at),
        "invited_by": invitation.invited_by,
        "created_at": invitation.created_at.isoformat() if invitation.created_at else None,
        "expires_at": invitation.expires_at.isoformat(),
    }


def pending_invitations(session: Session, node: Node) -> list[Invitation]:
    """The node's invites that can still be accepted, oldest first."""
    rows = session.scalars(
        select(Invitation)
        .where(
            Invitation.node_id == node.id,
            Invitation.status == "pending",
            Invitation.expires_at > now(),
        )
        .order_by(Invitation.created_at, Invitation.id)
    )
    return list(rows)


# --- granting and revoking --------------------------------------------------------------------------------


def require_assign(principal: Principal, role: str, path: Path) -> None:
    """Raise unless the principal may grant, revoke or invite `role` on the node at `path`."""
    if role not in ROLE_PERMISSIONS:
        raise MembershipError(f"unknown role {role!r}")
    if principal.may_assign(role, path):
        return
    if not principal.can(Permission.MEMBER_WRITE, path):
        raise NotAllowed("outside your part of the tree")
    raise NotAllowed(
        f"you cannot hand out {role} on {path[-1]}: it would give more than your own roles there"
    )


@dataclass(frozen=True)
class NotAdmitted:
    """Why a user may not use their tenant yet (TEMPA-216)."""

    reason: str
    """`join_pending`, `join_denied` or `invite_pending`: the code tempa-web shows a message for."""
    message: str


def not_admitted(session: Session, user: User) -> NotAdmitted | None:
    """None when `user` is admitted to their tenant; else why not. A pending user (`pending_since`) is
    admitted once they hold any role. Works in the user's tenant (the session is bound to it)."""
    if user.pending_since is None:
        return None
    if session.scalar(select(func.count()).select_from(Member).where(Member.user_id == user.id)):
        return None
    tenant = session.get(Tenant, user.tenant_id)
    name = tenant.name if tenant is not None else user.tenant_id
    join = session.scalar(
        select(JoinRequest.status)
        .where(JoinRequest.tenant_id == user.tenant_id, JoinRequest.user_id == user.id)
        .order_by(JoinRequest.created_at.desc())
        .limit(1)
    )
    if join == "pending":
        return NotAdmitted(
            "join_pending",
            f"Your request to join {name} is waiting for an admin's approval. Sign in again once it is "
            "approved.",
        )
    if join == "denied":
        return NotAdmitted(
            "join_denied", f"Your request to join {name} was declined. Ask one of its admins for an invite."
        )
    return NotAdmitted(
        "invite_pending", f"Accept your invite to {name} first: open the invite link and choose Accept."
    )


def add_manual(session: Session, user: User, node: Node, role: str, source: str = "manual") -> bool:
    """Give the user a role managed in Tempa on the node (`manual`, or `partner` for a role a partner gives
    one of its people, TEMPA-168); False when they already have it from that source."""
    if source not in TEMPA_SOURCES:
        raise ValueError(source)
    if session.get(Member, (user.id, node.id, role, source)) is not None:
        return False
    session.add(Member(user_id=user.id, node_id=node.id, role=role, source=source))
    user.pending_since = None  # a role admits the person (TEMPA-216): an accepted invite, an approved join
    if user.default_node_id is None:
        # Someone who only has Tempa-managed roles still needs a default team for repos that are not in the
        # registry: the first node they are given becomes it (a config default always wins at Entra sync).
        user.default_node_id = node.id
    forget_profiles(session, user_id=user.id)
    session.flush()
    return True


def grant(session: Session, principal: Principal, ref: NodeRef, user: User, role: str) -> bool:
    """Grant `role` on the node to the user as a manual role. Idempotent: False when they already had it."""
    require_assign(principal, role, ref.path)
    added = add_manual(session, user, ref.node, role)
    if added:
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.MEMBER_GRANT,
            target=user.email,
            node=ref.path,
            details={"role": role, "source": "manual"},
        )
    return added


def remove_role(session: Session, user: User, node: Node, role: str, source: str) -> bool:
    """Take a role managed in Tempa (`manual` or `partner`) away; False when the user does not have it from
    that source. Callers check who may and audit."""
    if source not in TEMPA_SOURCES:
        raise ValueError(source)
    member = session.get(Member, (user.id, node.id, role, source))
    if member is None:
        return False
    session.delete(member)
    session.flush()
    still_there = session.scalar(
        select(func.count()).select_from(Member).where(Member.user_id == user.id, Member.node_id == node.id)
    )
    if user.default_node_id == node.id and not still_there:
        user.default_node_id = None
    forget_profiles(session, user_id=user.id)
    return True


def revoke(
    session: Session, principal: Principal, ref: NodeRef, user: User, role: str, source: str = "manual"
) -> None:
    """Revoke a role managed in Tempa: `manual`, or `partner` (a role the tenant's partner gave one of its
    people, TEMPA-168: the tenant's admins take it away like any other). A role from the config repo is owned
    by the config/Entra sync: 409."""
    require_assign(principal, role, ref.path)
    if not remove_role(session, user, ref.node, role, source):
        if source == "manual" and session.get(Member, (user.id, ref.node.id, role, "config")) is not None:
            raise Conflict(
                f"{user.email} has {role} on {ref.key} from the config repo (an Entra group mapped in its "
                "tenant.yaml or node.yaml). Tempa cannot revoke it: change the group mapping in the config "
                "repo or the group's members in Entra."
            )
        raise NotFound(f"{user.email} has no {source} {role} role on {ref.key}")
    partner = source == "partner"
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.PARTNER_ACCESS_REVOKE if partner else audit.Action.MEMBER_REVOKE,
        target=user.email,
        node=ref.path,
        details={"role": role, "source": source} | ({"by": "client"} if partner else {}),
    )


# --- invites ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Invited:
    invitation: Invitation
    accept_url: str | None
    """The accept link, for the inviting admin to share: only when no mail was sent."""
    delivered: bool
    """A mail transport took the invite."""


def invite_mail(
    settings: Settings, invitation: Invitation, node: Node, link: str, brand: TenantBranding | None = None
) -> OutgoingMail:
    """The invite. A branded tenant's (#676) ends with its display name and "Powered by Tempa · Devleaps"."""
    role = ROLE_LABELS.get(invitation.role, invitation.role)
    return OutgoingMail(
        to=invitation.email,
        subject=f"You are invited to {node.name} in Tempa",
        body=(
            f"{invitation.invited_by} invited you to {node.name} in Tempa as {role}.\n\n"
            f"Accept the invite: {link}\n\n"
            f"The link works once and until {invitation.expires_at:%Y-%m-%d %H:%M} UTC. Sign in with the "
            "account you use for work; if you did not expect this invite, ignore this mail.\n"
            f"{branding.mail_footer(brand)}"
        ),
    )


def invite(
    session: Session,
    principal: Principal,
    settings: Settings,
    transport: MailTransport | None,
    ref: NodeRef,
    email: str,
    role: str,
) -> Invited:
    """Invite an address to the node with a role. A pending invite for the same address, node and role is
    replaced (its link stops working). Mails the link when a transport is configured; otherwise, or when
    sending fails, the link is returned for the admin to share."""
    require_assign(principal, role, ref.path)
    address = normalise_email(email)
    at = now()
    replaced: list[str] = []
    for old in session.scalars(
        select(Invitation)
        .where(
            Invitation.tenant_id == principal.tenant_id,
            Invitation.node_id == ref.node.id,
            Invitation.email == address,
            Invitation.role == role,
            Invitation.status == "pending",
        )
        .with_for_update()
    ):
        if effective_status(old, at) == "expired":
            old.status = "expired"
        else:
            old.status, old.revoked_at, old.revoked_by = "revoked", at, principal.actor
            replaced.append(str(old.id))
    token = new_token()
    invitation = Invitation(
        tenant_id=principal.tenant_id,
        node_id=ref.node.id,
        email=address,
        role=role,
        token_hash=hash_token(token),
        status="pending",
        invited_by=principal.actor,
        expires_at=at + timedelta(days=settings.invitation_ttl_days),
        created_at=at,
    )
    session.add(invitation)
    session.flush()

    link = accept_link(settings, token)
    delivered = False
    if transport is not None:
        try:
            brand = branding.load(session, principal.tenant_id)
            transport.send(invite_mail(settings, invitation, ref.node, link, brand), settings.mail_from)
            delivered = True
        except MailError as exc:
            log.warning(
                "invitation %s: the %s transport failed (%s); returning the link",
                invitation.id,
                transport.name,
                exc,
            )
    log.info(
        "invitation %s to %s as %s: %s",
        invitation.id,
        ref.key,
        role,
        "mailed" if delivered else "link returned to the admin",
    )
    details: dict[str, Any] = {
        "role": role,
        "invitation": str(invitation.id),
        "delivery": "mail" if delivered else "link",
        "expires_at": invitation.expires_at.isoformat(),
    }
    if replaced:
        details["replaces"] = replaced
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.MEMBER_INVITE,
        target=address,
        node=ref.path,
        details=details,
    )
    return Invited(invitation=invitation, accept_url=None if delivered else link, delivered=delivered)


def revoke_invitation(session: Session, principal: Principal, invitation_id: uuid.UUID) -> NodeRef:
    """Withdraw a pending invite: its link stops working."""
    invitation = session.scalar(
        select(Invitation)
        .where(Invitation.tenant_id == principal.tenant_id, Invitation.id == invitation_id)
        .with_for_update()
    )
    if invitation is None:
        raise NotFound("no such invite")
    node = session.get(Node, invitation.node_id)
    assert node is not None
    ref = NodeRef(node, node_paths(session, principal.tenant_id)[node.id])
    require_assign(principal, invitation.role, ref.path)
    status = effective_status(invitation)
    if status != "pending":
        raise Conflict(f"the invite is already {status}")
    invitation.status, invitation.revoked_at, invitation.revoked_by = "revoked", now(), principal.actor
    session.flush()
    audit.record(
        session,
        tenant_id=principal.tenant_id,
        actor=principal.actor,
        action=audit.Action.MEMBER_INVITE_REVOKE,
        target=invitation.email,
        node=ref.path,
        details={"role": invitation.role, "invitation": str(invitation.id)},
    )
    return ref


@dataclass(frozen=True)
class Accepted:
    node: str
    path: Path
    role: str
    granted: bool
    """False when the person already had the role manually."""

    def json(self) -> dict[str, Any]:
        return {"node": self.node, "path": ".".join(self.path), "role": self.role, "granted": self.granted}


def _accept(session: Session, user: User, invitation: Invitation, via: str) -> Accepted:
    node = session.get(Node, invitation.node_id)
    assert node is not None
    path = node_paths(session, user.tenant_id)[node.id]
    granted = add_manual(session, user, node, invitation.role)
    invitation.status, invitation.accepted_at, invitation.accepted_by = "accepted", now(), user.id
    session.flush()
    audit.record(
        session,
        tenant_id=user.tenant_id,
        actor=user.email,
        action=audit.Action.MEMBER_INVITE_ACCEPT,
        target=invitation.email,
        node=path,
        details={
            "role": invitation.role,
            "invitation": str(invitation.id),
            "via": via,
            "invited_by": invitation.invited_by,
        },
    )
    if granted:
        audit.record(
            session,
            tenant_id=user.tenant_id,
            actor=user.email,
            action=audit.Action.MEMBER_GRANT,
            target=user.email,
            node=path,
            details={"role": invitation.role, "source": "manual", "invitation": str(invitation.id)},
        )
    log.info("invitation %s accepted (%s)", invitation.id, via)
    return Accepted(node=node.key, path=path, role=invitation.role, granted=granted)


def _require_pending(invitation: Invitation) -> None:
    status = effective_status(invitation)
    if status == "expired":
        raise Gone(f"This invite expired on {invitation.expires_at:%Y-%m-%d}. Ask for a new one.")
    if status == "accepted":
        raise Gone("This invite was already used. Each invite link works once.")
    if status == "revoked":
        raise Gone("This invite was withdrawn. Ask for a new one.")


def invitation_tenant(session: Session, token: str) -> str | None:
    """The tenant of a still pending invite token, before the person is bound to a tenant (TEMPA-066).

    The token selects the tenant the accept works in, so someone signed in through another tenant's directory
    can join it. None for an unknown token. An expired, used or withdrawn invite raises Gone, so a spent token
    never makes anyone a member anywhere. Reviewed system context: the tenant is what is being looked up, and
    only by the token's hash.
    """
    with system_context(session, "invite token: the invitation's tenant"):
        invitation = session.scalar(
            select(Invitation).where(Invitation.token_hash == hash_token(token.strip()))
        )
        if invitation is None:
            return None
        _require_pending(invitation)
        return invitation.tenant_id


@dataclass(frozen=True)
class InvitePreview:
    """What a person sees before accepting an invite (TEMPA-222): who invites them to what, until when."""

    tenant_id: str
    organisation: str
    inviter: str
    role: str
    node: str
    email: str
    expires_at: datetime

    def json(self) -> dict[str, Any]:
        return {
            "tenant": self.tenant_id,
            "organisation": self.organisation,
            "inviter": self.inviter,
            "role": self.role,
            "role_label": ROLE_LABELS.get(self.role, self.role),
            "node": self.node,
            "email": self.email,
            "expires_at": self.expires_at.isoformat(),
        }


def preview_invitation(session: Session, token: str) -> InvitePreview:
    """The invite a token is for (TEMPA-222); NotFound for an unknown token, Gone for a spent one. Reviewed
    system context: looked up by the token's hash only, and what it answers is what the invite mail says."""
    with system_context(session, "invite token: the invitation's tenant"):
        invitation = session.scalar(
            select(Invitation).where(Invitation.token_hash == hash_token(token.strip()))
        )
        if invitation is None:
            raise NotFound("This invite link is not valid. Ask whoever invited you for a new link.")
        _require_pending(invitation)
        tenant = session.get(Tenant, invitation.tenant_id)
        node = session.get(Node, invitation.node_id)
        return InvitePreview(
            tenant_id=invitation.tenant_id,
            organisation=tenant.name if tenant is not None else invitation.tenant_id,
            inviter=invitation.invited_by,
            role=invitation.role,
            node=node.key if node is not None else "",
            email=invitation.email,
            expires_at=invitation.expires_at,
        )


def check_address(preview: InvitePreview, verified: bool, signed_in_as: str, *, confirmed: bool) -> None:
    """Who may accept an invite sent to another address (TEMPA-222). `verified`: the person's account has a
    login with the invited address, verified by its provider. A developer invite needs the person's explicit
    confirmation (Conflict without it); a higher role only the invited address (NotAllowed): ask the inviter
    to invite this address instead."""
    if verified:
        return
    if preview.role != "developer":
        raise NotAllowed(
            f"This invite is for {preview.email} and gives the {ROLE_LABELS.get(preview.role, preview.role)} "
            f"role, so only that address can accept it. You are signed in as {signed_in_as}: ask "
            f"{preview.inviter} to invite {signed_in_as} instead."
        )
    if not confirmed:
        raise Conflict(
            f"This invite was sent to {preview.email}, and you are signed in as {signed_in_as}. Confirm that "
            "you want to accept it with this account."
        )


def accept_token(session: Session, user: User, token: str) -> Accepted:
    """Accept the invite whose token this is, for the signed-in `user`. The invite must be for the user's
    tenant (row-level security shows no other; the accept route signs the person in to the invite's tenant
    first, see `invitation_tenant`); the address it was sent to does not have to match the login's: the token
    is the proof."""
    invitation = session.scalar(
        select(Invitation)
        .where(Invitation.tenant_id == user.tenant_id, Invitation.token_hash == hash_token(token.strip()))
        .with_for_update()
    )
    if invitation is None:
        raise NotFound("This invite link is not valid. Ask whoever invited you for a new link.")
    _require_pending(invitation)
    return _accept(session, user, invitation, via="token")


def invited_tenants(session: Session, email: str) -> list[tuple[str, str, str]]:
    """The tenants with a pending invite for this address, as (id, name, status), before any tenant is chosen
    (TEMPA-063): a login whose provider verified the address may enter them, and its sign-in then accepts the
    invites (`accept_for_verified_email`). The caller vouches that the address is verified. Reviewed system
    context: tenant ids and names by one exact address, nothing about the invites themselves."""
    address = email.strip().lower()
    if not address:
        return []
    with system_context(session, "sign-in: the tenants that invited a verified address"):
        rows = session.execute(
            select(Tenant.id, Tenant.name, Tenant.status)
            .join(Invitation, Invitation.tenant_id == Tenant.id)
            .where(Invitation.email == address, Invitation.status == "pending", Invitation.expires_at > now())
            .distinct()
            .order_by(Tenant.id)
        ).all()
    return [(row.id, row.name, row.status or "active") for row in rows]


def accept_for_verified_email(session: Session, user: User, email: str) -> list[Accepted]:
    """At sign-in: accept every pending invite of the tenant for this address. The caller vouches that the
    login's provider verified the address (never call it for an unverified one)."""
    invitations = session.scalars(
        select(Invitation)
        .where(
            Invitation.tenant_id == user.tenant_id,
            Invitation.email == email.strip().lower(),
            Invitation.status == "pending",
            Invitation.expires_at > now(),
        )
        .order_by(Invitation.created_at, Invitation.id)
        .with_for_update()
    ).all()
    return [_accept(session, user, invitation, via="verified_email") for invitation in invitations]
