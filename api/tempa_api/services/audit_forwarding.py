"""Forwarding a tenant's audit log to its SIEM (TEMPA-133, docs/audit.md "Forwarding").

One destination per tenant, off until a platform owner sets one:

- `webhook`: `POST` of `{"source": "tempa", "tenant": ..., "events": [...]}` (each event an exported row,
  `audit.export.export_row`), signed with HMAC-SHA256 over `<timestamp>.<body>` with the tenant's
  `audit_webhook_secret`: `Tempa-Signature: t=<unix seconds>,v1=<hex>`.
- `otlp`: OTLP/HTTP JSON logs (`resourceLogs`) to the full logs URL (`.../v1/logs`), one log record per row
  with the row's fields as `tempa.audit.*` attributes, and the headers stored in `audit_otlp_credential`
  (`Authorization`, `X-API-Key`, ...).

Delivery is at least once: the rows after `cursor` go in id order, at most `BATCH` at a time, and the cursor
moves only when the destination answers 2xx. A failure keeps the cursor and waits `backoff(failures)` before
the next try. Every event carries its row's `hash`, unique and stable: receivers dedupe on it; the batch's
`Idempotency-Key` header is the hash of its row hashes.

The URL is untrusted input tempa-api connects to: https on 443 only, no credentials, query or fragment, a
public host (`git_url.check_host`) and, at every delivery, every address it resolves to public; the request
goes to the checked address with the host name kept for TLS (no DNS rebinding). No redirects are followed.
Errors name a status or the refused rule, never a secret or a response body.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from tempa_api.audit.export import export_row
from tempa_api.config import Settings
from tempa_api.db import get_engine
from tempa_api.db.models import AuditForwarding, AuditLog, Tenant
from tempa_api.db.rls import bind_tenant, system_context
from tempa_api.secret_store import KekProvider, kek_provider
from tempa_api.services import git_url
from tempa_api.services import tenant_secrets as ts
from tempa_api.services.git_url import GitUrl, GitUrlError, Resolver

log = logging.getLogger(__name__)

KINDS = ("webhook", "otlp")
SECRET_NAMES = {"webhook": "audit_webhook_secret", "otlp": "audit_otlp_credential"}
"""The tenant secret each kind uses (`tenant_secrets`)."""
BATCH = 100
MAX_BATCHES_PER_RUN = 20
"""Per tenant and run of the job, so one tenant's backlog does not hold up the others."""
FIRST_BACKOFF = timedelta(seconds=30)
MAX_BACKOFF = timedelta(hours=1)
TIMEOUT_SECONDS = 10.0
MAX_URL = 2048
SIGNATURE_HEADER = "Tempa-Signature"
USER_AGENT = "tempa-audit-forwarder"


class ForwardingError(Exception):
    """A refused forwarding setting; `status` is the HTTP status."""

    status = 422


class DeliveryFailed(Exception):
    """A delivery that reached no answer (timeout, TLS, connection); the message names no secret."""


# --- the destination ----------------------------------------------------------------------------------------


def check_url(url: str) -> GitUrl:
    """A destination's https URL, checked (syntax and host, no DNS), as a GitUrl for `git_url.resolve`."""
    if not url or len(url) > MAX_URL or url != url.strip() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise ForwardingError(f"a destination URL is 1 to {MAX_URL} characters without spaces")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ForwardingError("not a valid URL (check the host and port)") from None
    if parts.scheme != "https":
        raise ForwardingError("a destination URL is https://")
    if parts.username is not None or "@" in parts.netloc:
        raise ForwardingError("no credentials in the URL: store them as the destination's secret")
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise ForwardingError(
            "a destination URL has no query string or fragment (credentials go in the secret)"
        )
    if not parts.hostname:
        raise ForwardingError("a destination URL names a host")
    if port not in (None, 443):
        # tempa-api's egress allows HTTPS on 443 only (docs/operations/deploy-hardening.md, "Egress").
        raise ForwardingError("a destination listens on port 443 (tempa-api's egress allows no other)")
    try:
        host = git_url.check_host(parts.hostname)
    except GitUrlError as exc:
        raise ForwardingError(str(exc)) from None
    return GitUrl(url, "https", host, port, None, parts.path or "/")


def host_of(url: str) -> str:
    """The host a destination URL names (for the audit log and the settings: never its path)."""
    return urlsplit(url).hostname or ""


@dataclass(frozen=True)
class Outbound:
    """One request to a destination: to `address`, with `host` for TLS and the `Host` header."""

    url: str
    host: str
    address: str
    port: int
    path: str
    headers: dict[str, str]
    body: bytes


Sender = Callable[[Outbound], int]
"""Sends a request and returns the status code; raises DeliveryFailed when no answer came."""


def http_sender(outbound: Outbound, transport: httpx.BaseTransport | None = None) -> int:
    """The real sender: https to the checked address, the host name for SNI and certificate checks.
    `transport`: tests only."""
    literal = f"[{outbound.address}]" if ":" in outbound.address else outbound.address
    target = f"https://{literal}:{outbound.port}{outbound.path}"
    host = outbound.host if outbound.port == 443 else f"{outbound.host}:{outbound.port}"
    try:
        with httpx.Client(
            timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=False, transport=transport
        ) as client:
            response = client.post(
                target,
                content=outbound.body,
                headers=outbound.headers | {"Host": host},
                extensions={"sni_hostname": outbound.host},
            )
    except httpx.HTTPError as exc:
        raise DeliveryFailed(f"no answer from {outbound.host} ({type(exc).__name__})") from None
    return response.status_code


# --- the payloads -------------------------------------------------------------------------------------------


def _attribute(key: str, value: Any) -> dict[str, Any]:
    if isinstance(value, int) and not isinstance(value, bool):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": value}}


def otlp_record(event: dict[str, Any]) -> dict[str, Any]:
    """One audit row as an OTLP log record: the action as its event name and body, every field as a
    `tempa.audit.*` attribute (`details` as its canonical JSON), so the far side can check the hash."""
    at = datetime.fromisoformat(event["at"])
    nanos = str(int(at.timestamp()) * 1_000_000_000 + at.microsecond * 1000)
    details = json.dumps(event["details"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    fields = {**event, "details": details}
    return {
        "timeUnixNano": nanos,
        "observedTimeUnixNano": nanos,
        "severityNumber": 9,
        "severityText": "INFO",
        "eventName": event["action"],
        "body": {"stringValue": event["action"]},
        "attributes": [_attribute(f"tempa.audit.{k}", v) for k, v in fields.items() if v is not None],
    }


def otlp_body(tenant_id: str, events: Sequence[dict[str, Any]]) -> bytes:
    resource = [_attribute("service.name", "tempa"), _attribute("tempa.tenant", tenant_id)]
    scope = {"scope": {"name": "tempa.audit"}, "logRecords": [otlp_record(e) for e in events]}
    return json.dumps(
        {"resourceLogs": [{"resource": {"attributes": resource}, "scopeLogs": [scope]}]}
    ).encode()


def webhook_body(tenant_id: str, events: Sequence[dict[str, Any]]) -> bytes:
    return json.dumps({"source": "tempa", "tenant": tenant_id, "events": list(events)}).encode()


def sign(secret: bytes, timestamp: int, body: bytes) -> str:
    """The `Tempa-Signature` header: HMAC-SHA256 of `<timestamp>.<body>`, as `t=<timestamp>,v1=<hex>`."""
    mac = hmac.new(secret, f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def idempotency_key(events: Sequence[dict[str, Any]]) -> str:
    return hashlib.sha256("\n".join(e["hash"] for e in events).encode()).hexdigest()


def request_for(
    kind: str, tenant_id: str, events: Sequence[dict[str, Any]], secret: bytes, now: datetime
) -> tuple[dict[str, str], bytes]:
    """The headers and body of one delivery."""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "Idempotency-Key": idempotency_key(events),
    }
    if kind == "webhook":
        body = webhook_body(tenant_id, events)
        return headers | {SIGNATURE_HEADER: sign(secret, int(now.timestamp()), body)}, body
    return ts.mcp_headers(secret) | headers, otlp_body(tenant_id, events)


def backoff(failures: int) -> timedelta:
    """How long to wait after `failures` failed deliveries in a row: 30 s, doubling, at most an hour."""
    factor: int = 2 ** min(max(failures - 1, 0), 16)
    return min(FIRST_BACKOFF * factor, MAX_BACKOFF)


# --- delivery -----------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    tenant_id: str
    sent: int = 0
    """Rows the destination acknowledged."""
    error: str | None = None
    batches: int = 0
    pending: bool = field(default=False)
    """More rows are waiting (a full batch went)."""


def _failed(row: AuditForwarding, error: str, now: datetime) -> None:
    row.failures += 1
    row.last_error = error
    row.next_attempt_at = now + backoff(row.failures)


def deliver_once(
    session: Session,
    kek: KekProvider | None,
    tenant_id: str,
    send: Sender,
    resolver: Resolver,
    now: datetime,
) -> Outcome:
    """One batch for a tenant, in a session bound to it; commits. A replica that finds the row locked by
    another skips it (`SKIP LOCKED`), so replicas never send the same batch at the same time."""
    outcome = Outcome(tenant_id)
    row = session.scalar(
        select(AuditForwarding)
        .where(AuditForwarding.tenant_id == tenant_id)
        .with_for_update(skip_locked=True)
    )
    if row is None or not row.enabled or (row.next_attempt_at is not None and row.next_attempt_at > now):
        session.rollback()
        return outcome
    rows = session.scalars(
        select(AuditLog)
        .where(AuditLog.tenant_id == tenant_id, AuditLog.id > row.cursor)
        .order_by(AuditLog.id)
        .limit(BATCH)
    ).all()
    if not rows:
        session.rollback()
        return outcome
    events = [export_row(r) for r in rows]
    secret = ts.reveal(session, kek, tenant_id, row.secret_name)
    try:
        if secret is None:
            raise DeliveryFailed(f"the secret {row.secret_name} is not set (or the secret store is off)")
        destination = check_url(row.url)
        address = git_url.resolve(destination, resolver)
        headers, body = request_for(row.kind, tenant_id, events, secret, now)
        status = send(
            Outbound(
                row.url,
                destination.host,
                address,
                destination.effective_port,
                destination.path,
                headers,
                body,
            )
        )
        if not 200 <= status < 300:
            raise DeliveryFailed(f"the destination answered {status}")
    except (DeliveryFailed, ForwardingError, GitUrlError) as exc:
        # git_url's messages end in a Git-specific hint ("; Tempa only connects to public Git servers").
        error = str(exc).split(";", 1)[0]
        _failed(row, error, now)
        outcome.error = error
    else:
        row.cursor = rows[-1].id
        row.failures, row.last_error, row.next_attempt_at, row.last_success_at = 0, None, None, now
        outcome.sent, outcome.batches, outcome.pending = len(rows), 1, len(rows) == BATCH
    session.commit()
    return outcome


def deliver_tenant(
    session: Session, kek: KekProvider | None, tenant_id: str, send: Sender, resolver: Resolver
) -> Outcome:
    """Batches until the tenant is caught up, a delivery fails, or `MAX_BATCHES_PER_RUN`."""
    total = Outcome(tenant_id)
    for _ in range(MAX_BATCHES_PER_RUN):
        outcome = deliver_once(session, kek, tenant_id, send, resolver, datetime.now(UTC))
        total.sent += outcome.sent
        total.batches += outcome.batches
        total.error = outcome.error
        total.pending = outcome.pending
        if not outcome.pending or outcome.error:
            break
    return total


def tenants_to_forward(session: Session, now: datetime) -> list[str]:
    """Tenants with an enabled destination that is due (ids only)."""
    with system_context(session, "audit forwarding: tenants with a destination"):
        query = (
            select(AuditForwarding.tenant_id)
            .join(Tenant, Tenant.id == AuditForwarding.tenant_id)
            .where(
                AuditForwarding.enabled,
                Tenant.status != "deleting",
                (AuditForwarding.next_attempt_at.is_(None)) | (AuditForwarding.next_attempt_at <= now),
            )
            .order_by(AuditForwarding.tenant_id)
        )
        return list(session.scalars(query))


def forward_everywhere(
    settings: Settings, send: Sender = http_sender, resolver: Resolver | None = None
) -> list[Outcome]:
    """Every due tenant, each in a session of its own bound to it."""
    factory = sessionmaker(get_engine(settings), expire_on_commit=False)
    kek = kek_provider(settings)
    with factory() as session:
        tenants = tenants_to_forward(session, datetime.now(UTC))
        session.commit()
    outcomes = []
    for tenant in tenants:
        with factory() as session:
            bind_tenant(session, tenant)
            try:
                outcome = deliver_tenant(session, kek, tenant, send, resolver or socket.getaddrinfo)
            except SQLAlchemyError as exc:
                session.rollback()
                outcome = Outcome(tenant, error=f"database: {type(exc).__name__}")
        if outcome.error:
            log.warning("audit forwarding of tenant %s failed: %s", tenant, outcome.error)
        outcomes.append(outcome)
    return outcomes


async def forward_loop(settings: Settings, first_delay: float = 30.0) -> None:
    """Every `audit_forward_seconds`, deliver what every due tenant's destination has not acknowledged yet."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            await asyncio.to_thread(forward_everywhere, settings)
        except Exception:
            log.exception("audit forwarding failed")
        await asyncio.sleep(max(5.0, float(settings.audit_forward_seconds)))


# --- the setting --------------------------------------------------------------------------------------------


def chain_head(session: Session, tenant_id: str) -> AuditLog | None:
    return session.scalar(
        select(AuditLog).where(AuditLog.tenant_id == tenant_id).order_by(AuditLog.id.desc()).limit(1)
    )


def pending(session: Session, row: AuditForwarding) -> int:
    """Rows the destination has not acknowledged yet."""
    count = session.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.tenant_id == row.tenant_id, AuditLog.id > row.cursor)
    )
    return int(count or 0)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def forwarding_json(session: Session, row: AuditForwarding | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "kind": row.kind,
        "url": row.url,
        "host": host_of(row.url),
        "secret_name": row.secret_name,
        "has_secret": row.secret_name in ts.names(session, row.tenant_id),
        "enabled": row.enabled,
        "cursor": row.cursor,
        "pending": pending(session, row),
        "failures": row.failures,
        "last_error": row.last_error,
        "last_success_at": _iso(row.last_success_at),
        "next_attempt_at": _iso(row.next_attempt_at),
        "updated_by": row.updated_by,
        "updated_at": _iso(row.updated_at),
    }


def put(
    session: Session,
    tenant_id: str,
    actor: str,
    *,
    kind: str,
    url: str,
    enabled: bool,
    start: str | None,
) -> tuple[AuditForwarding, bool]:
    """Set the tenant's destination (validated; its secret must be stored first). `start`: `now` (the rows
    from here on), `beginning` (the whole log) or None (keep the cursor; `now` for a new destination). Resets
    the backoff. Returns the row and whether it was new. Not committed."""
    if kind not in KINDS:
        raise ForwardingError("kind is webhook or otlp")
    if start not in (None, "now", "beginning"):
        raise ForwardingError("start is now or beginning")
    check_url(url)
    secret_name = SECRET_NAMES[kind]
    if secret_name not in ts.names(session, tenant_id):
        raise ForwardingError(
            f"store the destination's secret {secret_name} first (PUT /v1/tenant/secrets/{secret_name})"
        )
    row = session.scalar(
        select(AuditForwarding).where(AuditForwarding.tenant_id == tenant_id).with_for_update()
    )
    new = row is None
    if new:
        start = start or "now"
    head = chain_head(session, tenant_id) if start == "now" else None
    if row is None:
        row = AuditForwarding(tenant_id=tenant_id, created_by=actor, cursor=0)
        session.add(row)
    if start is not None:
        row.cursor = head.id if head is not None else 0
    row.kind, row.url, row.secret_name, row.enabled, row.updated_by = kind, url, secret_name, enabled, actor
    row.failures, row.last_error, row.next_attempt_at = 0, None, None
    row.updated_at = datetime.now(UTC)
    session.flush()
    return row, new


def remove(session: Session, tenant_id: str) -> AuditForwarding | None:
    """Remove the tenant's destination (its secret stays). Not committed."""
    row = session.scalar(select(AuditForwarding).where(AuditForwarding.tenant_id == tenant_id))
    if row is not None:
        session.delete(row)
        session.flush()
    return row
