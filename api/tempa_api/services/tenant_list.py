"""Tenant lists and the partner relationship columns the core keeps (TEMPA-253, TEMPA-168, TEMPA-325).

The operators' tenant list (core) and a partner's client list (the cloud module) search, sort and page tenants
the same way, and both show whether a tenant has a platform owner of its own. A client's library labels the
packs of the partner that manages it (TEMPA-169): `tenants.partner_id` is the core's schema, whether or not
the cloud module, which creates partners and clients, runs.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import Invitation, Member, Tenant, User
from tempa_api.db.rls import bind_tenant, system_context

TenantSort = Literal["name", "id", "created_at", "status"]
Order = Literal["asc", "desc"]
OwnerState = Literal["joined", "invited", "expired", "none"]
BilledTo = Literal["client", "partner"]
"""Who pays for a partner's client (TEMPA-170): the client itself or its partner."""
MAX_PAGE = 200

SORT_COLUMNS: dict[str, Any] = {
    "name": func.lower(Tenant.name),
    "id": Tenant.id,
    "created_at": Tenant.created_at,
    "status": Tenant.status,
}


@contextmanager
def tenant_session(settings: Settings, tenant_id: str) -> Iterator[Session]:
    """A session of its own, bound to one tenant: row-level security shows it that tenant only."""
    with Session(get_engine(settings), expire_on_commit=False) as session:
        bind_tenant(session, tenant_id)
        yield session


def matching(q: str | None) -> list[Any]:
    """The condition for `q` in a tenant's id or name (case-insensitive, `%` and `_` taken literally); none
    for an empty `q`. Shared by the operator's tenant list and a partner's client list (TEMPA-253)."""
    if not q or not q.strip():
        return []
    text = q.strip()
    return [Tenant.id.icontains(text, autoescape=True) | Tenant.name.icontains(text, autoescape=True)]


def ordering(sort: TenantSort, order: Order) -> list[Any]:
    """ORDER BY for a tenant list: the column, ties by id in the same direction."""
    column = SORT_COLUMNS[sort]
    return [column.desc(), Tenant.id.desc()] if order == "desc" else [column.asc(), Tenant.id.asc()]


def next_offset(offset: int, shown: int, total: int) -> int | None:
    """The next page's offset, or None on the last page. Pure."""
    end = offset + shown
    return end if shown and end < total else None


def owner_state(joined: bool, invites: list[tuple[str, datetime]], at: datetime) -> OwnerState:
    """Whether a tenant has a platform owner of its own: `joined` (one holds the role), `invited` (an invite
    is open), `expired` (only invites nobody used in time) or `none`. Pure."""
    if joined:
        return "joined"
    if any(status == "pending" and expires > at for status, expires in invites):
        return "invited"
    return "expired" if invites else "none"


def owner_states(session: Session, ids: list[str]) -> dict[str, OwnerState]:
    """`owner_state` per tenant (a partner's client, or any tenant for operators): a state, never who. Inside
    the caller's system context."""
    joined = set(
        session.scalars(
            select(User.tenant_id)
            .join(Member, Member.user_id == User.id)
            .where(User.tenant_id.in_(ids), Member.role == "platform_owner", Member.source != "partner")
            .distinct()
        )
    )
    invites: dict[str, list[tuple[str, datetime]]] = {}
    rows = session.execute(
        select(Invitation.tenant_id, Invitation.status, Invitation.expires_at).where(
            Invitation.tenant_id.in_(ids),
            Invitation.role == "platform_owner",
            Invitation.status.in_(("pending", "expired")),
        )
    )
    for tenant, status, expires in rows:
        invites.setdefault(tenant, []).append((status, expires))
    at = datetime.now(UTC)
    return {i: owner_state(i in joined, invites.get(i, []), at) for i in ids}


def partner_name(session: Session, partner_id: str) -> str | None:
    """The name (nothing else) of the partner that manages the caller's tenant, for the client's admins.
    Reviewed system context: one row's name by the id the client's own row names."""
    with system_context(session, "partner: the client's partner's name"):
        return session.scalar(select(Tenant.name).where(Tenant.id == partner_id))


def partner_label(session: Session, tenant_id: str) -> dict[str, str] | None:
    """`{id, name}` of the partner that manages the tenant, or None; labels its packs "from <partner>" in the
    client's library (TEMPA-169). `session` is bound to the tenant."""
    partner_id = session.scalar(select(Tenant.partner_id).where(Tenant.id == tenant_id))
    if not partner_id:
        return None
    return {"id": partner_id, "name": partner_name(session, partner_id) or partner_id}
