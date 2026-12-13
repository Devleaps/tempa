"""One telemetry data set for the telemetry stores (TEMPA-329, TEMPA-331): every kind of row a store question
reads, as ingest leaves it (scrubbed, pseudonymised, stamped with the tenant's claims), for two tenants.

Times are whole microseconds (Postgres keeps no more), relative to now, so the queries' periods hold them.
"""

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from google.protobuf.message import Message
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from tempa_api.auth.principal import Path
from tempa_api.telemetry.processing import Scrubber, process_logs, process_metrics, process_traces
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry.token import TelemetryClaims
from tests import telemetry_samples as s

EMAIL = "dev@example.com"
NODE_PATH = "devleaps.opco-nl.dept-delivery.team-platform"
SCOPE: list[Path] = [("devleaps", "opco-nl")]
OUTSIDE: list[Path] = [("devleaps", "opco-sr")]


@dataclass(frozen=True)
class DataSet:
    """The sessions and keys of one run (unique per run, so stores that keep earlier runs answer alike)."""

    run: str
    tenant: str
    other: str

    @property
    def claude(self) -> str:
        return f"cc-{self.run}"

    @property
    def codex(self) -> str:
        return f"cx-{self.run}"

    @property
    def copilot(self) -> str:
        return f"cp-{self.run}"

    @property
    def other_session(self) -> str:
        return f"ot-{self.run}"

    @property
    def key(self) -> str:
        return f"acme-example/billing#{int(hashlib.sha256(self.run.encode()).hexdigest()[:5], 16)}"

    def user(self, tenant: str) -> str:
        """The pseudonym of the samples' user in a tenant."""
        return pseudonymise(tenant_salt(s.PSEUDONYM_SECRET, tenant), "user-1")


def claims(tenant: str) -> TelemetryClaims:
    return s.claims(tenant=tenant).model_copy(update={"work_board": "named", "tool_details": True})


def _micro(nanos: int) -> int:
    return nanos - nanos % 1000


def _whole_microseconds[M: Message](export: M) -> M:
    if isinstance(export, ExportLogsServiceRequest):
        for rl in export.resource_logs:
            for sl in rl.scope_logs:
                for record in sl.log_records:
                    record.time_unix_nano = _micro(record.time_unix_nano)
                    record.observed_time_unix_nano = _micro(record.observed_time_unix_nano)
    elif isinstance(export, ExportTraceServiceRequest):
        for rs in export.resource_spans:
            for ss in rs.scope_spans:
                for span in ss.spans:
                    span.start_time_unix_nano = _micro(span.start_time_unix_nano)
                    span.end_time_unix_nano = _micro(span.end_time_unix_nano)
    elif isinstance(export, ExportMetricsServiceRequest):
        for rm in export.resource_metrics:
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    for point in metric.sum.data_points:
                        point.time_unix_nano = _micro(point.time_unix_nano)
                        point.start_time_unix_nano = _micro(point.start_time_unix_nano)
    return export


def processed[M: Message](tenant: str, export: M) -> M:
    """The export as ingest leaves it for `tenant`."""
    scrubber = Scrubber(claims=claims(tenant), salt=tenant_salt(s.PSEUDONYM_SECRET, tenant))
    if isinstance(export, ExportLogsServiceRequest):
        process_logs(export, scrubber)
    elif isinstance(export, ExportMetricsServiceRequest):
        process_metrics(export, scrubber)
    elif isinstance(export, ExportTraceServiceRequest):
        process_traces(export, scrubber)
    return _whole_microseconds(export)


def exports(data: DataSet) -> Iterator[tuple[str, Message]]:
    """(tenant, export) in the order a harness would send them."""
    t = data.tenant
    yield t, s.claude_code_logs(data.claude, EMAIL)
    yield t, s.claude_code_metrics(data.claude, EMAIL)
    yield t, s.tempa_logs(data.claude, harness="claude-code", reason="use --force-with-lease")
    yield t, s.ask_logs(data.claude, "gh api", tool_use_id=f"toolu-{data.run}")
    yield (
        t,
        s.claude_code_answer_logs(
            data.claude, EMAIL, "accept", "user_temporary", tool_use_id=f"toolu-{data.run}"
        ),
    )
    yield t, s.ask_logs(data.claude, "curl", policy_ids=["network", "egress"], tool_name="WebFetch")
    yield t, s.work_logs(data.claude, data.key)
    yield t, s.codex_logs(data.codex)
    yield t, s.copilot_traces(data.copilot, EMAIL)
    yield data.other, s.tempa_logs(data.other_session, harness="codex")
    yield data.other, s.work_logs(data.other_session, data.key)


def load(data: DataSet) -> list[tuple[str, Message]]:
    return [(tenant, processed(tenant, export)) for tenant, export in exports(data)]


def period(now: datetime | None = None) -> tuple[datetime, datetime]:
    """A period that holds every row of the data set."""
    now = now or datetime.now(UTC)
    return now - timedelta(hours=1), now + timedelta(minutes=5)
