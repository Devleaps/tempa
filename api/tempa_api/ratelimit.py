"""Rate limits per tenant, per device and per client address (TEMPA-056, docs/operations.md "Rate limits").

One token bucket per key, holding a minute's worth of requests (or records, for telemetry ingest) and
refilling continuously. A request must fit in every bucket it is checked against (the tenant's and, for decide
and profile, its device's); one that does not is answered 429 with Retry-After. TEMPA-054's ingest quota is
the `ingest` limit here.

The limits are named; each has a default from the environment (`TEMPA_LIMIT_<NAME>_PER_MINUTE`, see
`Settings`) and the operator can override the tenant- and device-scoped ones for a tenant in its platform
settings (`limits.<name>_per_minute`, `services/tenant_settings.py`). 0 turns a limit off.

The buckets live in this process: with several tempa-api replicas every limit is effectively multiplied by the
number of replicas. A store shared by the replicas is a follow-up (docs/operations.md).
"""

import hashlib
import ipaddress
import logging
import math
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import Tenant
from tempa_api.services.sync_status import REPLICA
from tempa_api.services.tenant_settings import LimitKey, stored_platform

log = logging.getLogger(__name__)

Scope = Literal["tenant", "device", "ip", "address"]
TenantLimit = Literal[
    "decide", "profile", "heartbeat", "mcp", "mcp_session", "config_upload", "config_webhook"
]
"""Limits per tenant; decide and profile also have a per-device limit, `<name>_device`."""
IpLimit = Literal[
    "device_code",
    "device_token",
    "device_page",
    "signin",
    "email_request",
    "email_code",
    "oauth_register",
    "oauth_token",
    "signup",
    "signup_check",
    "funnel",
    "contact",
    "webhook",
    "github_app_bind",
]
"""Limits per client address, on endpoints that are called before anyone is signed in."""
AddressLimit = Literal["email_request", "email_code"]
"""Limits per e-mail address (TEMPA-063), whoever asks: `<name>_address`."""
PER_DEVICE: frozenset[str] = frozenset({"decide", "profile"})


@dataclass(frozen=True)
class Limit:
    """One bucket a request has to fit in."""

    name: str
    """The limit's name, as in the settings and the logs: decide, decide_device, device_code, ingest, ..."""
    scope: Scope
    subject: str
    """Whose bucket: a tenant id, a device id or a client address. Never logged."""
    per_minute: int
    """Requests (or records) per minute; 0 or less is no limit."""
    tenant: str | None = None
    """The tenant, for the log line; None for limits per client address."""


@dataclass(frozen=True)
class Refusal:
    limit: Limit
    retry_after: int
    """Seconds until the request would fit."""


@dataclass
class _Bucket:
    per_minute: int
    tokens: float
    at: float
    refused: int = 0
    """Refusals since the last log line about this bucket."""
    logged_at: float | None = None


class RateLimiter:
    """Token buckets of a minute's worth, keyed by (limit, scope, subject). Thread-safe; one per process."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        sweep_every: float = 60.0,
        log_every: float = 60.0,
    ) -> None:
        self._clock = clock
        self._buckets: dict[tuple[str, str, str], _Bucket] = {}
        self._lock = threading.Lock()
        self._sweep_every = sweep_every
        self._swept_at = clock()
        self._log_every = log_every
        self.refusals: Counter[tuple[str, str]] = Counter()
        """Refused requests per (limit, scope) since the process started: the in-process counter."""
        self.tenant_refusals: Counter[tuple[str, str]] = Counter()
        """Refused requests per (tenant, limit) since the process started, for the operator console
        (TEMPA-057); limits per client address have no tenant and are only in `refusals`."""
        self.started_at = datetime.now(UTC)
        """When this process's counters started (they reset with the process)."""

    def refusals_json(self, tenant: str | None = None) -> dict[str, Any]:
        """The counters for operators, labelled with this replica and since when they count: every limit's
        refusals (installation-wide), or one tenant's per limit."""
        with self._lock:
            if tenant is None:
                counts = [
                    {"limit": name, "scope": scope, "refused": n}
                    for (name, scope), n in sorted(self.refusals.items())
                ]
            else:
                counts = [
                    {"limit": name, "refused": n}
                    for (who, name), n in sorted(self.tenant_refusals.items())
                    if who == tenant
                ]
        return {"replica": REPLICA, "since": self.started_at.isoformat(), "refusals": counts}

    def admit(self, limits: Sequence[Limit], cost: int = 1) -> Refusal | None:
        """Take `cost` from every limit's bucket, or from none: None when it fits all, else the refusal.

        A request larger than a whole bucket is admitted when that bucket is full and leaves it in debt, so a
        big telemetry batch is never refused forever. When several buckets refuse, the longest wait wins.
        """
        active = [limit for limit in limits if limit.per_minute > 0]
        if cost <= 0 or not active:
            return None
        now = self._clock()
        report: tuple[Limit, int, int] | None = None
        with self._lock:
            self._sweep(now)
            buckets = [(limit, self._refilled(limit, now)) for limit in active]
            waits = []
            for limit, bucket in buckets:
                needed = min(cost, limit.per_minute)
                if bucket.tokens < needed:
                    seconds = (needed - bucket.tokens) * 60 / limit.per_minute
                    waits.append((max(1, math.ceil(seconds)), limit, bucket))
            if not waits:
                for _, bucket in buckets:
                    bucket.tokens -= cost
                return None
            wait, limit, bucket = max(waits, key=lambda w: w[0])
            self.refusals[(limit.name, limit.scope)] += 1
            if limit.tenant is not None:
                self.tenant_refusals[(limit.tenant, limit.name)] += 1
            bucket.refused += 1
            if bucket.logged_at is None or now - bucket.logged_at >= self._log_every:
                report = (limit, wait, bucket.refused)
                bucket.logged_at, bucket.refused = now, 0
        if report is not None:
            log_hit(*report)
        return Refusal(limit, wait)

    def _refilled(self, limit: Limit, now: float) -> _Bucket:
        key = (limit.name, limit.scope, limit.subject)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(limit.per_minute, limit.per_minute, now)
            return bucket
        elapsed = max(now - bucket.at, 0.0)
        # A changed limit applies at once: the bucket never holds more than the current limit.
        bucket.tokens = min(limit.per_minute, bucket.tokens + elapsed * limit.per_minute / 60)
        bucket.per_minute, bucket.at = limit.per_minute, now
        return bucket

    def _sweep(self, now: float) -> None:
        """Forget buckets that have refilled completely, so keys (client addresses) cannot pile up.

        A forgotten bucket's refusals since its last log line are not logged; `refusals` still counts them.
        """
        if now - self._swept_at < self._sweep_every:
            return
        self._swept_at = now
        full = [
            key
            for key, b in self._buckets.items()
            if b.tokens + max(now - b.at, 0.0) * b.per_minute / 60 >= b.per_minute
        ]
        for key in full:
            del self._buckets[key]

    def __len__(self) -> int:
        return len(self._buckets)


def log_hit(limit: Limit, retry_after: int, refused: int) -> None:
    """One structured line per bucket at most once a minute: the limit, its scope and the tenant. The device
    id and the client address are personal data and are never logged."""
    log.warning(
        "rate limit hit: limit=%s scope=%s tenant=%s per_minute=%d retry_after=%d refused=%d",
        limit.name,
        limit.scope,
        limit.tenant or "-",
        limit.per_minute,
        retry_after,
        refused,
        extra={
            "rate_limit": {
                "limit": limit.name,
                "scope": limit.scope,
                "tenant": limit.tenant,
                "per_minute": limit.per_minute,
                "retry_after": retry_after,
                "refused": refused,
            }
        },
    )


def too_many(refusal: Refusal) -> HTTPException:
    """The 429 for a refusal; its message names the limit, never whose bucket it was."""
    whose = {
        "tenant": "your organisation",
        "device": "this device",
        "ip": "your network address",
        "address": "this e-mail address",
    }
    return HTTPException(
        status_code=429,
        detail=(
            f"Too many requests: the {refusal.limit.name} limit for {whose[refusal.limit.scope]} is used up, "
            f"retry in {refusal.retry_after} s"
        ),
        headers={"Retry-After": str(refusal.retry_after)},
    )


def get_rate_limiter(request: Request) -> RateLimiter:
    """The app's limiter, one per process (`create_app` makes it)."""
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]


# --- per tenant and per device ------------------------------------------------------------------------------


def overrides_by_name(limits: Mapping[LimitKey, int] | None) -> dict[str, int]:
    """The tenant settings' `limits` (`decide_per_minute`: 20000, ...) by limit name (`decide`: 20000)."""
    return {key.removesuffix("_per_minute"): value for key, value in (limits or {}).items()}


class TenantOverrides:
    """The tenants' limit overrides, from their platform settings (`limits`, TEMPA-052's
    `tenants.platform_settings`, assigned by the operator), read at most once a minute per tenant per
    process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl: float = 60.0) -> None:
        self._clock = clock
        self._ttl = ttl
        self._cache: dict[str, tuple[float, dict[str, int]]] = {}
        self._lock = threading.Lock()

    def of(self, session: Session, tenant_id: str) -> dict[str, int]:
        now = self._clock()
        with self._lock:
            hit = self._cache.get(tenant_id)
        if hit is not None and now - hit[0] < self._ttl:
            return hit[1]
        # The session is bound to the caller's tenant, so this is its own row; a malformed `limits` counts as
        # unset (stored_platform), never as an error.
        stored = session.scalar(select(Tenant.platform_settings).where(Tenant.id == tenant_id))
        overrides = overrides_by_name(stored_platform(stored).limits)
        with self._lock:
            self._cache[tenant_id] = (now, overrides)
        return overrides

    def forget(self, tenant_id: str) -> None:
        """Read the tenant's overrides again on its next request (the operator changed them, TEMPA-057);
        other replicas follow within the minute."""
        with self._lock:
            self._cache.pop(tenant_id, None)


def default_per_minute(settings: Settings, name: str) -> int:
    value: int = getattr(settings, f"limit_{name}_per_minute")
    return value


def tenant_limits(
    name: TenantLimit,
    *,
    tenant: str,
    device: str | None,
    settings: Settings,
    overrides: Mapping[str, int],
) -> list[Limit]:
    """The buckets a request of `tenant` (from `device`, if any) to the `name` endpoint must fit in."""

    def per_minute(limit_name: str) -> int:
        return overrides.get(limit_name, default_per_minute(settings, limit_name))

    limits = [Limit(name, "tenant", tenant, per_minute(name), tenant)]
    if device is not None and name in PER_DEVICE:
        device_limit = f"{name}_device"
        limits.append(Limit(device_limit, "device", device, per_minute(device_limit), tenant))
    return limits


def enforce_tenant(
    request: Request,
    session: Session,
    settings: Settings,
    name: TenantLimit,
    *,
    tenant: str,
    device: str | None,
) -> None:
    """Count one `name` request of the tenant (and device); raises the 429 when it does not fit."""
    overrides: TenantOverrides = request.app.state.tenant_overrides
    limits = tenant_limits(
        name, tenant=tenant, device=device, settings=settings, overrides=overrides.of(session, tenant)
    )
    refusal = get_rate_limiter(request).admit(limits)
    if refusal is not None:
        raise too_many(refusal)


# --- per client address -------------------------------------------------------------------------------------


def client_address(request: Request, trusted_proxy_hops: int) -> str:
    """The caller's address as our own ingress saw it, for limits per address.

    Every proxy appends the address it saw to X-Forwarded-For and the client can write anything before them,
    so the address is the hop `trusted_proxy_hops` from the right, never the first (as Bridge's
    TRUSTED_PROXY_HOPS, bridge#220). Without that many hops (no proxy in front, as locally and in tests) it
    is the peer address. IPv6 addresses count per /64, the block one subscriber usually gets.
    """
    candidate: str | None = None
    if trusted_proxy_hops > 0:
        chain = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
        if len(chain) >= trusted_proxy_hops:
            candidate = chain[-trusted_proxy_hops]
    if candidate is None:
        candidate = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return candidate or "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((address, 64), strict=False))
    return str(address)


def ip_refusal(request: Request, settings: Settings, name: IpLimit) -> Refusal | None:
    """Count one `name` request from the caller's address: None when it fits, else the refusal. The bucket is
    keyed by a hash of the address (TEMPA-105), so the limiter holds no client addresses either."""
    address = client_address(request, settings.trusted_proxy_hops)
    subject = hashlib.sha256(address.encode()).hexdigest()
    limit = Limit(name, "ip", subject, default_per_minute(settings, f"{name}_ip"))
    return get_rate_limiter(request).admit([limit])


def address_refusal(request: Request, settings: Settings, name: AddressLimit, email: str) -> Refusal | None:
    """Count one `name` request for an e-mail address (TEMPA-063): None when it fits, else the refusal. The
    bucket is keyed by a hash of the address, so the limiter holds no addresses."""
    subject = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    limit = Limit(name, "address", subject, default_per_minute(settings, f"{name}_address"))
    return get_rate_limiter(request).admit([limit])
