"""The operators' search (TEMPA-282): one box for tenants (id, name), people (e-mail) and devices (name, id)
across every tenant, each result naming the tenant whose operator page it links to.

Reads in one reviewed system context (the operator works in the home tenant, the rows are in every tenant), as
parameterised `ILIKE` matches with the wildcards of the query escaped, at most `LIMIT` results per kind. The
route records every search in the home tenant's audit log (`operator.search`).
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from tempa_api.db.models import Device, Tenant, User
from tempa_api.db.rls import system_context

MIN_LENGTH = 2
MAX_LENGTH = 200
LIMIT = 20
"""Results per kind; `truncated` says when there were more."""


@dataclass(frozen=True)
class Found:
    tenants: list[dict[str, Any]]
    people: list[dict[str, Any]]
    devices: list[dict[str, Any]]
    truncated: bool

    def counts(self) -> dict[str, int]:
        return {"tenants": len(self.tenants), "people": len(self.people), "devices": len(self.devices)}

    def json(self) -> dict[str, Any]:
        return {
            "tenants": self.tenants,
            "people": self.people,
            "devices": self.devices,
            "limit": LIMIT,
            "truncated": self.truncated,
        }


def _escape(query: str) -> str:
    """The query as a literal inside an `ILIKE` pattern (escape character `\\`)."""
    return query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search(session: Session, query: str) -> Found:
    """Tenants whose id or name contains `query`, people (a user of a tenant) whose e-mail contains it, and
    devices whose name contains it or whose id starts with it (the whole id included); case-insensitive."""
    query = query.strip()
    inside = f"%{_escape(query)}%"
    prefix = f"{_escape(query.lower())}%"
    with system_context(session, "operator: search"):
        tenants = session.execute(
            select(Tenant.id, Tenant.name, Tenant.status)
            .where(Tenant.id.ilike(inside, escape="\\") | Tenant.name.ilike(inside, escape="\\"))
            .order_by(Tenant.id)
            .limit(LIMIT + 1)
        ).all()
        people = session.execute(
            select(User.id, User.email, User.name, User.tenant_id, Tenant.name.label("tenant_name"))
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(User.email.ilike(inside, escape="\\"))
            .order_by(User.email, User.tenant_id)
            .limit(LIMIT + 1)
        ).all()
        device_match = Device.name.ilike(inside, escape="\\") | cast(Device.id, String).like(
            prefix, escape="\\"
        )
        devices = session.execute(
            select(
                Device.id,
                Device.name,
                Device.last_seen_at,
                Device.revoked_at,
                User.email,
                User.tenant_id,
                Tenant.name.label("tenant_name"),
            )
            .join(User, User.id == Device.user_id)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(device_match)
            .order_by(Device.name, Device.id)
            .limit(LIMIT + 1)
        ).all()
    return Found(
        tenants=[{"id": t.id, "name": t.name, "status": t.status} for t in tenants[:LIMIT]],
        people=[
            {
                "user_id": str(p.id),
                "email": p.email,
                "name": p.name,
                "tenant": p.tenant_id,
                "tenant_name": p.tenant_name,
            }
            for p in people[:LIMIT]
        ],
        devices=[
            {
                "id": str(d.id),
                "name": d.name,
                "owner": d.email,
                "tenant": d.tenant_id,
                "tenant_name": d.tenant_name,
                "last_seen_at": d.last_seen_at.isoformat() if d.last_seen_at else None,
                "revoked": d.revoked_at is not None,
            }
            for d in devices[:LIMIT]
        ],
        truncated=any(len(rows) > LIMIT for rows in (tenants, people, devices)),
    )
