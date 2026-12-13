"""Whether a tenant may be used (TEMPA-055): `active`, `suspended` or `deleting`.

A suspended tenant keeps every row, but nothing of it works: its authenticated requests answer 403 (device
tokens, Entra, the MCP server's calls), the device flow refuses sign-ins into it and ingest refuses its
telemetry. The CLI falls back to its cached profile's offline rules on that 403, so developers are never
blocked. A tenant being deleted is refused the same way.

The checks read the tenant's own row in the session's context (the request is bound to the tenant already),
so they need no system context. Ingest has no database session of its own (TEMPA-054 keeps it database-free):
`StatusCache` looks the status up at most every 30 seconds per tenant and process.
"""

import logging
import threading
import time
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import Tenant
from tempa_api.db.rls import bind_tenant

log = logging.getLogger(__name__)

ACTIVE = "active"
SUSPENDED = "suspended"
DELETING = "deleting"

SUSPENDED_MESSAGE = "This Tempa organisation is suspended. Ask your Tempa administrator."
DELETING_MESSAGE = "This Tempa organisation is being deleted."


class TenantInactive(Exception):
    """The tenant is suspended or being deleted: refuse the request (403) with this message."""

    def __init__(self, tenant_id: str, status: str) -> None:
        super().__init__(SUSPENDED_MESSAGE if status == SUSPENDED else DELETING_MESSAGE)
        self.tenant_id = tenant_id
        self.status = status


def status_of(session: Session, tenant_id: str) -> str:
    """The tenant's status as the session sees it. No row yet (the home tenant before its first sign-in or
    publish) counts as active."""
    tenant = session.get(Tenant, tenant_id)
    return tenant.status if tenant is not None else ACTIVE


def ensure_active(session: Session, tenant_id: str) -> None:
    """Raises TenantInactive unless the tenant is active."""
    status = status_of(session, tenant_id)
    if status != ACTIVE:
        raise TenantInactive(tenant_id, status)


class StatusCache:
    """The tenants' statuses for ingest, looked up at most once per `ttl` seconds per tenant and process.

    A lookup that fails (the database is down) counts as active for one `ttl`: ingest never depended on the
    database, and suspension is not a security boundary for it (the telemetry token is valid and the data is
    the tenant's own). Operator actions in this process forget the tenant at once; other replicas follow
    within `ttl`.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl: float = 30.0) -> None:
        self._clock = clock
        self._ttl = ttl
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def status(self, settings: Settings, tenant_id: str) -> str:
        now = self._clock()
        with self._lock:
            hit = self._cache.get(tenant_id)
        if hit is not None and now - hit[0] < self._ttl:
            return hit[1]
        status = self._lookup(settings, tenant_id)
        with self._lock:
            self._cache[tenant_id] = (now, status)
        return status

    def forget(self, tenant_id: str) -> None:
        with self._lock:
            self._cache.pop(tenant_id, None)

    @staticmethod
    def _lookup(settings: Settings, tenant_id: str) -> str:
        try:
            with Session(get_engine(settings)) as session:
                bind_tenant(session, tenant_id)  # its own row only
                status = session.scalar(select(Tenant.status).where(Tenant.id == tenant_id))
        except SQLAlchemyError as exc:
            log.warning(
                "tenant status lookup failed, ingest treats the tenant as active: %s", type(exc).__name__
            )
            return ACTIVE
        return status or ACTIVE


def get_status_cache(request: Request) -> StatusCache:
    """The app's cache, one per process (`create_app` makes it)."""
    cache: StatusCache = request.app.state.tenant_statuses
    return cache


StatusCacheDep = Annotated[StatusCache, Depends(get_status_cache)]
