"""Ingest quota per tenant: telemetry records per minute (TEMPA-054), through the rate limiter (TEMPA-056).

A record is one log record, span or metric data point. Each tenant has a bucket that holds a minute's worth of
records and refills continuously; a request that does not fit is answered 429 with Retry-After. The limit is
`TEMPA_TELEMETRY_INGEST_PER_MINUTE` unless the tenant's settings override it (`limits.ingest_per_minute` or
`telemetry.ingest_per_minute`, carried in the telemetry token so ingest needs no database). 0 turns the limit
off. The buckets live in this process (`tempa_api.ratelimit`).
"""

from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from tempa_api.ratelimit import Limit

LIMIT_NAME = "ingest"


def ingest_limit(tenant: str, per_minute: int) -> Limit:
    """The tenant's ingest bucket; take the request's record count from it."""
    return Limit(LIMIT_NAME, "tenant", tenant, per_minute, tenant)


def count_records(export: Message) -> int:
    """Log records, spans or metric data points in an export request (0 for anything else)."""
    if isinstance(export, ExportLogsServiceRequest):
        return sum(len(scope.log_records) for rl in export.resource_logs for scope in rl.scope_logs)
    if isinstance(export, ExportTraceServiceRequest):
        return sum(len(scope.spans) for rs in export.resource_spans for scope in rs.scope_spans)
    if not isinstance(export, ExportMetricsServiceRequest):
        return 0
    total = 0
    for rm in export.resource_metrics:
        for scope in rm.scope_metrics:
            for metric in scope.metrics:
                kind = metric.WhichOneof("data")
                if kind:
                    total += len(getattr(metric, kind).data_points)
    return total
