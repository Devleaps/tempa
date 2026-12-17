"""OTLP as the Postgres store's rows (TEMPA-329). Pure: no I/O.

Ingest has already scrubbed, pseudonymised and stamped the export (`telemetry.processing`); this turns what is
left into one row per log record, span and metric data point, with the columns the store's questions read.
The columns follow what the ClickHouse exporter and the views in deploy/clickhouse/views.sql make of the same
export, so both stores answer alike (tests/integration/test_store_parity.py, TEMPA-331):

- attributes are text, as the exporter's `Map(String, String)` holds them (`attribute_text`);
- a log record's event name, session, harness and activity as the `events` view derives them;
- a data point's harness as `metric_points` does (an unstamped `claude-code*` counter is Claude Code's);
- a span's tokens and AI units as `genai_spans` reads them.
"""

import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.metrics.v1.metrics_pb2 import AggregationTemporality, Metric
from opentelemetry.proto.trace.v1.trace_pb2 import Status

Row = dict[str, Any]

DEFAULT_EVENTS_DAYS = 90
DEFAULT_AGGREGATES_DAYS = 396
"""The retention of a row without `tempa.retention_days`, as the ClickHouse TTLs fall back to."""

PROMPT_EVENTS = ("claude_code.user_prompt", "codex.user_prompt", "gemini_cli.user_prompt", "hook.prompt")
API_REQUEST_EVENTS = (
    "claude_code.api_request",
    "codex.api_request",
    "gemini_cli.api_request",
    "hook.model_call",
)
API_ERROR_EVENTS = ("claude_code.api_error", "gemini_cli.api_error")
TOOL_RESULT_EVENTS = (
    "claude_code.tool_result",
    "codex.tool_result",
    "gemini_cli.tool_call",
    "hook.tool_result",
)

STATUS_TEXT = {
    Status.STATUS_CODE_UNSET: "Unset",
    Status.STATUS_CODE_OK: "Ok",
    Status.STATUS_CODE_ERROR: "Error",
}


def attribute_text(value: AnyValue) -> str:
    """A value as text, as the collector's `AsString` writes it: numbers without an exponent, lists and maps
    as JSON."""
    kind = value.WhichOneof("value")
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return "true" if value.bool_value else "false"
    if kind == "int_value":
        return str(value.int_value)
    if kind == "double_value":
        return _float_text(value.double_value)
    if kind == "bytes_value":
        return value.bytes_value.hex()
    if kind in ("array_value", "kvlist_value"):
        return json.dumps(_json(value), separators=(",", ":"))
    return ""


def _float_text(number: float) -> str:
    if number != number or number in (float("inf"), float("-inf")):
        return str(number)
    if number.is_integer():
        return str(int(number))
    text = repr(number)
    return format(Decimal(text), "f") if "e" in text else text


def _json(value: AnyValue) -> Any:
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_json(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _json(kv.value) for kv in value.kvlist_value.values}
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "int_value":
        return value.int_value
    if kind == "double_value":
        return value.double_value
    return None


def text_map(attributes: Iterable[KeyValue]) -> dict[str, str]:
    return {kv.key: attribute_text(kv.value) for kv in attributes}


def number(text: str | None) -> float:
    """`toFloat64OrZero`: the number in the text, or 0."""
    try:
        return float(text) if text else 0.0
    except ValueError:
        return 0.0


def whole(text: str | None) -> int:
    """`toUInt64OrZero`: the whole number in the text, or 0."""
    return int(text) if text and text.isascii() and text.isdigit() else 0


def policy_ids(text: str) -> list[str]:
    """A decision's policy ids: a JSON list or a comma-separated text, without empty ones."""
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            return []
        return [str(p) for p in parsed if isinstance(p, str) and p] if isinstance(parsed, list) else []
    return [p for p in text.split(",") if p]


EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def utc(nanos: int) -> datetime:
    """Nanoseconds since the epoch as a UTC time; Postgres keeps microseconds."""
    return EPOCH + timedelta(microseconds=nanos // 1000)


def _retention(resource: dict[str, str], default: int) -> int:
    days = whole(resource.get("tempa.retention_days")) or default
    return min(max(days, 1), 3650)


def _resource(resource: dict[str, str], default_days: int) -> Row:
    """The stamped resource attributes every row carries as columns."""
    return {
        "tenant_id": resource.get("tempa.tenant", ""),
        "node": resource.get("tempa.node", ""),
        "node_path": resource.get("tempa.node_path", ""),
        "team": resource.get("tempa.team", ""),
        "device": resource.get("tempa.device", ""),
        "user_hash": resource.get("tempa.user", ""),
        "profile_version": resource.get("tempa.profile_version", ""),
        "service": resource.get("service.name", ""),
        "retention_days": _retention(resource, default_days),
        "resource": {k: v for k, v in resource.items() if not k.startswith("tempa.")},
    }


def _stamped_harness(resource: dict[str, str], service: str, *, claude_code_fallback: bool) -> str:
    if resource.get("tempa.harness"):
        return resource["tempa.harness"]
    if claude_code_fallback and service.startswith("claude-code"):
        return "claude-code"
    return "unknown"


def _activity(event: str) -> str:
    if event in PROMPT_EVENTS:
        return "prompt"
    if event in API_REQUEST_EVENTS:
        return "api_request"
    if event in API_ERROR_EVENTS:
        return "api_error"
    if event in TOOL_RESULT_EVENTS:
        return "tool_result"
    return ""


def log_rows(request: ExportLogsServiceRequest) -> list[Row]:
    """One row per log record of a tenant, as the `events` view reads it."""
    rows: list[Row] = []
    for resource_logs in request.resource_logs:
        resource = text_map(resource_logs.resource.attributes)
        if not resource.get("tempa.tenant"):
            continue
        base = _resource(resource, DEFAULT_EVENTS_DAYS)
        service = base["service"]
        named = "named" if resource.get("tempa.work_board") == "named" else "team"
        for scope_logs in resource_logs.scope_logs:
            for record in scope_logs.log_records:
                attrs = text_map(record.attributes)
                body = attribute_text(record.body)
                raw = record.event_name or attrs.get("event.name") or body
                event = raw
                if service.startswith("claude-code") and not raw.startswith("claude_code."):
                    event = f"claude_code.{raw}"
                if service == "tempa-cli":
                    harness = attrs.get("harness") or "unknown"
                else:
                    harness = _stamped_harness(resource, service, claude_code_fallback=True)
                amount = 0.0
                if event == "codex.sse_event":
                    amount = number(attrs.get("input_token_count")) + number(attrs.get("output_token_count"))
                rows.append(
                    base
                    | {
                        "ts": utc(record.time_unix_nano or record.observed_time_unix_nano),
                        "event": event,
                        "session_id": attrs.get("session.id") or attrs.get("conversation.id") or "",
                        "harness": harness,
                        "activity": _activity(event),
                        "work_board": named,
                        "decision": attrs.get("decision", ""),
                        "policy_ids": policy_ids(attrs.get("policy_ids", "")),
                        "amount": amount,
                        "body": body,
                        "attributes": attrs,
                    }
                )
    return rows


def _points(metric: Metric) -> Iterator[tuple[str, Any, float, bool]]:
    """(kind, point, value, delta) per data point."""
    kind = metric.WhichOneof("data")
    delta = AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA
    if kind == "sum":
        for p in metric.sum.data_points:
            value = p.as_double if p.WhichOneof("value") == "as_double" else float(p.as_int)
            yield kind, p, value, metric.sum.aggregation_temporality == delta
    elif kind == "gauge":
        for p in metric.gauge.data_points:
            value = p.as_double if p.WhichOneof("value") == "as_double" else float(p.as_int)
            yield kind, p, value, False
    elif kind == "histogram":
        for h in metric.histogram.data_points:
            yield kind, h, h.sum, metric.histogram.aggregation_temporality == delta
    elif kind == "exponential_histogram":
        for e in metric.exponential_histogram.data_points:
            yield kind, e, e.sum, metric.exponential_histogram.aggregation_temporality == delta
    elif kind == "summary":
        for s in metric.summary.data_points:
            yield kind, s, s.sum, False


def metric_rows(request: ExportMetricsServiceRequest) -> list[Row]:
    """One row per data point of a tenant (every metric type, as the exporter's five tables hold them)."""
    rows: list[Row] = []
    for resource_metrics in request.resource_metrics:
        resource = text_map(resource_metrics.resource.attributes)
        if not resource.get("tempa.tenant"):
            continue
        base = _resource(resource, DEFAULT_AGGREGATES_DAYS)
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                for kind, point, value, delta in _points(metric):
                    attrs = text_map(point.attributes)
                    rows.append(
                        base
                        | {
                            "ts": utc(point.time_unix_nano),
                            "metric": metric.name,
                            "kind": kind,
                            "value": value,
                            "is_delta": delta,
                            "session_id": attrs.get("session.id", ""),
                            # An unstamped counter of Claude Code is Claude Code's; other kinds say so only
                            # through the stamp (the `metric_points` view).
                            "harness": _stamped_harness(
                                resource, base["service"], claude_code_fallback=kind == "sum"
                            ),
                            "attributes": attrs,
                        }
                    )
    return rows


COUNTED_TOKENS = ("claude_code.token.usage", "gen_ai.client.token.usage", "codex.sse_event")
"""Token counts a session adds up as they come (Gemini CLI's, without its cache, too)."""


def _second(at: datetime) -> datetime:
    return at.replace(microsecond=0)


def _part(row: Row, session: str, kind: str) -> Row:
    """An empty partial total of one session and day, keyed as the rollup is."""
    at = _second(row["ts"])
    return {
        "tenant_id": row["tenant_id"],
        "ts": at.replace(hour=0, minute=0, second=0),
        "session_id": session,
        "retention_kind": kind,
        "retention_days": row["retention_days"],
        "node": row["node"],
        "node_path": row["node_path"],
        "team": row["team"],
        "device": row["device"],
        "user_hash": row["user_hash"],
        "seen_harness": "",
        "first_at": at,
        "last_at": at,
        "prompts": 0,
        "tool_results": 0,
        "policy_denials": 0,
        "cost_usd": 0.0,
        "counted_tokens": 0.0,
        "token_points": 0,
        "agent_turn_tokens": 0.0,
    }


_KEY = (
    "ts",
    "session_id",
    "retention_kind",
    "retention_days",
    "node_path",
    "node",
    "team",
    "device",
    "user_hash",
)


def session_days(table: str, rows: Iterable[Row]) -> list[Row]:
    """The rows' partial totals per session and day, by the rules of ClickHouse's `sessions` view and its
    rollups: log events (and Codex's tokens) and Copilot's agent turns keep the events retention, counters the
    aggregates one. Rows without a session add nothing. Pure."""
    parts: dict[tuple[Any, ...], Row] = {}
    for row in rows:
        source = _source(table, row)
        if source is None:
            continue
        session, kind = source
        part = _part(row, session, kind)
        key = tuple(part[k] for k in _KEY)
        total = parts.setdefault(key, part)
        at = _second(row["ts"])
        total["first_at"] = min(total["first_at"], at)
        total["last_at"] = max(total["last_at"], at)
        if row["harness"] != "unknown":
            total["seen_harness"] = max(total["seen_harness"], row["harness"])
        _add(total, table, row)
    return [parts[k] for k in sorted(parts, key=repr)]


def outcome(decision: str) -> str:
    """allow, deny or ask, whatever the harness calls it (the `tool_decisions` view)."""
    if decision in (
        "allow",
        "guidance",
        "accept",
        "auto_accept",
        "modify",
        "approved",
        "approved_for_session",
    ):
        return "allow"
    if decision in ("deny", "reject", "denied", "abort") or decision.startswith("denied-"):
        return "deny"
    if decision.startswith("approved-"):
        return "allow"
    return decision


ALLOWS = ("allow", "guidance", "accept", "auto_accept", "modify", "approved", "approved_for_session")
_DECISION_KEY = ("ts", "retention_days", "node_path", "node", "team", "harness", "policy_id", "decision")


def decision_days(rows: Iterable[Row]) -> list[Row]:
    """Tempa's own decisions (`policy.decision`) of log rows per day, node, team, harness, policy ('(none)':
    none) and decision: one count per policy (`decisions`) and one per decision (`decision_events`), as
    ClickHouse's `rollup_decision_days` adds them up. Pure."""
    parts: dict[tuple[Any, ...], Row] = {}
    for row in rows:
        if row["event"] != "policy.decision":
            continue
        day = row["ts"].replace(hour=0, minute=0, second=0, microsecond=0)
        for n, policy in enumerate(row["policy_ids"] or ["(none)"]):
            part = {
                "tenant_id": row["tenant_id"],
                "ts": day,
                "retention_days": row["retention_days"],
                "node_path": row["node_path"],
                "node": row["node"],
                "team": row["team"],
                "harness": row["harness"],
                "policy_id": policy,
                "decision": row["decision"],
                "outcome": outcome(row["decision"]),
                "decisions": 0,
                "decision_events": 0,
            }
            total = parts.setdefault(tuple(part[k] for k in _DECISION_KEY), part)
            total["decisions"] += 1
            total["decision_events"] += n == 0
    return [parts[k] for k in sorted(parts, key=repr)]


def _source(table: str, row: Row) -> tuple[str, str] | None:
    """(session, retention kind) of a row that counts in its session, else None."""
    if table == "telemetry_logs":
        return (row["session_id"], "events") if row["session_id"] else None
    if table == "telemetry_metrics":
        counts = row["kind"] == "sum" or (
            row["kind"] == "histogram"
            and row["metric"] == "gen_ai.client.token.usage"
            and row["harness"] != "gemini-cli"
        )
        return (row["session_id"], "aggregates") if counts and row["session_id"] and row["is_delta"] else None
    if row["conversation_id"] and row["operation"] == "invoke_agent":
        return row["conversation_id"], "events"
    return None


def _add(total: Row, table: str, row: Row) -> None:
    if table == "telemetry_logs":
        total["prompts"] += row["activity"] == "prompt"
        total["tool_results"] += row["activity"] == "tool_result"
        total["policy_denials"] += row["event"] == "policy.decision" and row["decision"] == "deny"
        if row["event"] == "codex.sse_event":
            total["counted_tokens"] += row["amount"]
    elif table == "telemetry_metrics":
        name = row["metric"]
        if name == "claude_code.cost.usage":
            total["cost_usd"] += row["value"]
        cache = name == "gemini_cli.token.usage" and row["attributes"].get("type", "") == "cache"
        if name in COUNTED_TOKENS or (name == "gemini_cli.token.usage" and not cache):
            total["counted_tokens"] += row["value"]
        total["token_points"] += name == "gen_ai.client.token.usage"
    else:
        total["agent_turn_tokens"] += row["amount"]


def span_rows(request: ExportTraceServiceRequest) -> list[Row]:
    """One row per span of a tenant, with the GenAI columns of the `genai_spans` view."""
    rows: list[Row] = []
    for resource_spans in request.resource_spans:
        resource = text_map(resource_spans.resource.attributes)
        if not resource.get("tempa.tenant"):
            continue
        base = _resource(resource, DEFAULT_EVENTS_DAYS)
        for scope_spans in resource_spans.scope_spans:
            for span in scope_spans.spans:
                attrs = text_map(span.attributes)
                rows.append(
                    base
                    | {
                        "ts": utc(span.start_time_unix_nano),
                        "span_name": span.name,
                        "trace_id": span.trace_id.hex(),
                        "span_id": span.span_id.hex(),
                        "duration_ms": max(span.end_time_unix_nano - span.start_time_unix_nano, 0)
                        / 1_000_000,
                        "status": STATUS_TEXT.get(span.status.code, "Unset"),
                        "conversation_id": attrs.get("gen_ai.conversation.id", ""),
                        "operation": attrs.get("gen_ai.operation.name", ""),
                        "harness": _stamped_harness(resource, base["service"], claude_code_fallback=False),
                        "amount": number(attrs.get("gen_ai.usage.input_tokens"))
                        + number(attrs.get("gen_ai.usage.output_tokens")),
                        "nano_aiu": whole(attrs.get("github.copilot.nano_aiu")),
                        "attributes": attrs,
                    }
                )
    return rows
