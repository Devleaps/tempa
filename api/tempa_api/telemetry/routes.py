"""Authenticating OTLP/HTTP ingest: `POST /v1/otlp/v1/{logs,metrics,traces}`.

Clients set `OTEL_EXPORTER_OTLP_ENDPOINT` to `<public url>/v1/otlp`; the OTLP SDKs append the signal path.
"""

import logging
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from tempa_api.config import Settings, SettingsDep
from tempa_api.db import get_engine
from tempa_api.ratelimit import RateLimiter, RateLimiterDep
from tempa_api.services.tenant_status import ACTIVE, SUSPENDED_MESSAGE, StatusCache, StatusCacheDep
from tempa_api.telemetry import codec
from tempa_api.telemetry.forwarder import Forwarder, ForwarderDep, ForwardError
from tempa_api.telemetry.processing import Scrubber, process_logs, process_metrics, process_traces
from tempa_api.telemetry.pseudonym import tenant_salt
from tempa_api.telemetry.quota import count_records, ingest_limit
from tempa_api.telemetry.token import InvalidTokenError, TelemetryClaims, verify
from tempa_api.telemetry.unlisted import UnlistedAttributes, UnlistedAttributesDep
from tempa_api.telemetry_store import StoreUnavailable
from tempa_api.telemetry_store.postgres import PostgresStore

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/otlp", tags=["telemetry"])

RETRY_AFTER_SECONDS = "5"
AuthorizationHeader = Annotated[str | None, Header()]


def get_ingest_store(settings: SettingsDep) -> PostgresStore | None:
    """The store ingest writes to itself: the Postgres store (TEMPA-329). The ClickHouse store is written by
    the OTEL Collector, so ingest only forwards to it."""
    if settings.telemetry_store_kind != "postgres":
        return None
    return PostgresStore(get_engine(settings))


IngestStoreDep = Annotated[PostgresStore | None, Depends(get_ingest_store)]


@router.post("/v1/logs")
async def ingest_logs(
    request: Request,
    settings: SettingsDep,
    forwarder: ForwarderDep,
    limiter: RateLimiterDep,
    statuses: StatusCacheDep,
    unlisted: UnlistedAttributesDep,
    store: IngestStoreDep,
    authorization: AuthorizationHeader = None,
) -> Response:
    return await _ingest(
        request,
        settings,
        forwarder,
        limiter,
        statuses,
        unlisted,
        store,
        authorization,
        path="/v1/logs",
        message=ExportLogsServiceRequest(),
        process=process_logs,
        response=ExportLogsServiceResponse(),
    )


@router.post("/v1/metrics")
async def ingest_metrics(
    request: Request,
    settings: SettingsDep,
    forwarder: ForwarderDep,
    limiter: RateLimiterDep,
    statuses: StatusCacheDep,
    unlisted: UnlistedAttributesDep,
    store: IngestStoreDep,
    authorization: AuthorizationHeader = None,
) -> Response:
    return await _ingest(
        request,
        settings,
        forwarder,
        limiter,
        statuses,
        unlisted,
        store,
        authorization,
        path="/v1/metrics",
        message=ExportMetricsServiceRequest(),
        process=process_metrics,
        response=ExportMetricsServiceResponse(),
    )


@router.post("/v1/traces")
async def ingest_traces(
    request: Request,
    settings: SettingsDep,
    forwarder: ForwarderDep,
    limiter: RateLimiterDep,
    statuses: StatusCacheDep,
    unlisted: UnlistedAttributesDep,
    store: IngestStoreDep,
    authorization: AuthorizationHeader = None,
) -> Response:
    """Spans: GitHub Copilot exports its tokens, model calls and tool calls as spans (TEMPA-165)."""
    return await _ingest(
        request,
        settings,
        forwarder,
        limiter,
        statuses,
        unlisted,
        store,
        authorization,
        path="/v1/traces",
        message=ExportTraceServiceRequest(),
        process=process_traces,
        response=ExportTraceServiceResponse(),
    )


async def _ingest[M: Message](
    request: Request,
    settings: Settings,
    forwarder: Forwarder,
    limiter: RateLimiter,
    statuses: StatusCache,
    unlisted: UnlistedAttributes,
    store: PostgresStore | None,
    authorization: str | None,
    *,
    path: str,
    message: M,
    process: Callable[[M, Scrubber], None],
    response: Message,
) -> Response:
    token_secret, pseudonym_secret = settings.telemetry_token_secret, settings.telemetry_pseudonym_secret
    if token_secret is None or pseudonym_secret is None:
        raise HTTPException(status_code=503, detail="telemetry ingest is not configured")
    claims = _authenticate(authorization, token_secret.get_secret_value(), settings.public_url.rstrip("/"))
    if await run_in_threadpool(statuses.status, settings, claims.tenant) != ACTIVE:
        # A suspended tenant's telemetry is refused, not stored (TEMPA-055); the CLI drops it.
        raise HTTPException(status_code=403, detail=SUSPENDED_MESSAGE)

    try:
        fmt = codec.media_format(request.headers.get("content-type"))
        length = int(request.headers.get("content-length") or 0)
        if length > codec.MAX_BODY_BYTES:
            raise codec.PayloadTooLargeError("body is too large")
        data = codec.decompress(await _bounded_body(request), request.headers.get("content-encoding"))
        export = codec.decode(data, fmt, message)
    except codec.UnsupportedMediaTypeError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    except codec.PayloadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (codec.PayloadError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    per_minute = (
        claims.ingest_per_minute
        if claims.ingest_per_minute is not None
        else settings.telemetry_ingest_per_minute
    )
    refusal = limiter.admit([ingest_limit(claims.tenant, per_minute)], cost=count_records(export))
    if refusal is not None:
        raise HTTPException(
            status_code=429,
            detail="the tenant's telemetry ingest quota is used up, retry later",
            headers={"Retry-After": str(refusal.retry_after)},
        )

    salt = tenant_salt(pseudonym_secret.get_secret_value(), claims.tenant)
    scrubber = Scrubber(claims=claims, salt=salt)
    process(export, scrubber)
    unlisted.record(claims.tenant, scrubber.unlisted)

    body, content_type = codec.encode(response, fmt)
    if store is not None:
        try:
            await run_in_threadpool(store.write, claims.tenant, export)
        except StoreUnavailable as exc:
            log.warning("the telemetry store did not take %s for tenant %s: %s", path, claims.tenant, exc)
            raise HTTPException(
                status_code=503,
                detail="telemetry backend unavailable, retry later",
                headers={"Retry-After": RETRY_AFTER_SECONDS},
            ) from exc
        if settings.otel_collector_url:
            # Stored already: a collector that fails loses this batch for the other OTEL products, and the
            # client is not asked to send it again (the store would count it twice).
            await _forward_after_store(forwarder, path, export)
        return Response(content=body, media_type=content_type)
    if not settings.otel_collector_url:
        raise HTTPException(status_code=503, detail="telemetry ingest is not configured")

    try:
        status = await forwarder.forward(path, export.SerializeToString())
    except ForwardError as exc:
        log.warning("collector unreachable: %s", exc)
        status = 503
    if status == 400:
        raise HTTPException(status_code=400, detail="the collector rejected the payload")
    if not 200 <= status < 300:
        log.warning("collector answered %s for %s", status, path)
        raise HTTPException(
            status_code=503,
            detail="telemetry backend unavailable, retry later",
            headers={"Retry-After": RETRY_AFTER_SECONDS},
        )
    return Response(content=body, media_type=content_type)


async def _forward_after_store(forwarder: Forwarder, path: str, export: Message) -> None:
    try:
        status = await forwarder.forward(path, export.SerializeToString())
    except ForwardError as exc:
        log.warning("collector unreachable, %s stored but not forwarded: %s", path, exc)
        return
    if not 200 <= status < 300:
        log.warning("collector answered %s, %s stored but not forwarded", status, path)


async def _bounded_body(request: Request) -> bytes:
    """The body, refused as soon as it passes `MAX_BODY_BYTES` while it is read (TEMPA-235): a chunked
    request has no Content-Length to check first."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > codec.MAX_BODY_BYTES:
            raise codec.PayloadTooLargeError("body is too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _authenticate(authorization: str | None, secret: str, issuer: str) -> TelemetryClaims:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=401, detail="bearer token required", headers={"WWW-Authenticate": "Bearer"}
        )
    try:
        return verify(token.strip(), secret=secret, issuer=issuer)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=401, detail="invalid telemetry token", headers={"WWW-Authenticate": "Bearer"}
        ) from exc
