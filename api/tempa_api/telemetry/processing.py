"""Scrub and enrich OTLP payloads before they reach the collector. Pure: no I/O.

For every resource, scope, record, data point, span, span event and span link attribute list:

- client supplied `tempa.*` keys are removed (only tempa-api asserts those);
- content keys are dropped unless the repo's profile opted in: prompt text (`prompt`, ...) needs
  `log_prompts`, tool details (`tool_input`, a work item's `title`, an `error` message, ...) need
  `log_tool_details`, raw API bodies both (#590, #648);
- every other key the public page "What Tempa collects" does not list (`LISTED_KEYS`, generated from
  web/src/lib/collected.json) is dropped, and its name counted in `Scrubber.unlisted` (#648);
- personal keys (`user.email`, `user.account_uuid`, ...) and the `repo` remote get their value replaced by the
  tenant pseudonym;
- Codex's `mcp_servers` keeps server names only (#648);
- an ask's `command_shape` and `tool_use_id` (#679) are kept only in their format (`FORMAT_KEYS`).

Then the resource is stamped with the `tempa.*` attributes from the verified token, and with the harness its
`service.name` belongs to (`tempa.harness`, TEMPA-136).
"""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from google.protobuf.internal.containers import RepeatedCompositeFieldContainer
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, ArrayValue, KeyValue
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    ExponentialHistogramDataPoint,
    HistogramDataPoint,
    Metric,
    NumberDataPoint,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource

from tempa_api.telemetry.harness import harness_of
from tempa_api.telemetry.listed import LISTED_KEYS
from tempa_api.telemetry.pseudonym import pseudonymise
from tempa_api.telemetry.token import TelemetryClaims

TEMPA_PREFIX = "tempa."

PERSONAL_KEYS = frozenset(
    {
        "user.email",
        "user.account_uuid",
        "user.account_id",
        "user.id",
        "user.name",
        "enduser.id",
        "enduser.directory_id",
        # GitHub Copilot's pseudonymous user id on its root span (TEMPA-165), pseudonymised per tenant too.
        "enduser.pseudo.id",
        "host.name",
    }
)
"""Identify a person. Replaced by the tenant pseudonym, so per-user counts still work."""

IDENTIFIER_KEYS = frozenset(
    {
        # The tempa CLI's `render.drift`: the repo's remote, which names a customer or a project (#648).
        "repo",
    }
)
"""Name a customer or a project. Replaced by the tenant pseudonym, so counts per repo still work."""

PSEUDONYMISED_KEYS = PERSONAL_KEYS | IDENTIFIER_KEYS

PROMPT_KEYS = frozenset(
    {
        # Claude Code events and spans (OTEL_LOG_USER_PROMPTS, OTEL_LOG_ASSISTANT_RESPONSES).
        "prompt",
        "prompt_text",
        "user_prompt",
        "response",
        "response.model_output",
        "new_context",
        "system_prompt",
        # GenAI semantic conventions: the conversation, which Copilot captures with `log_prompts`.
        "gen_ai.prompt",
        "gen_ai.completion",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.system_instructions",
        # Gemini CLI's events (TEMPA-156, packages/core/src/telemetry/types.ts): the request and response text
        # it sends whatever `logPrompts` says.
        "request_text",
        "response_text",
        # Codex's `codex.agent_communication` (TEMPA-149): what one agent sends another.
        "content",
    }
)
"""What people typed and what the model answered. Kept only when the repo's profile turns on `log_prompts`."""

TOOL_DETAIL_KEYS = frozenset(
    {
        # Claude Code events and spans (OTEL_LOG_TOOL_DETAILS).
        "tool_parameters",
        "tool_input",
        "tool.output",
        "full_command",
        "hook_definitions",
        "workspace.host_paths",
        # Gemini CLI's tool call arguments (TEMPA-156).
        "function_args",
        # Codex's `codex.tool_result` (TEMPA-149): a tool call's code or command and its output, sent whatever
        # `log_user_prompt` says.
        "arguments",
        "output",
        # GitHub Copilot's content-only span attributes (TEMPA-165): tool calls, results, definitions.
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "gen_ai.tool.definitions",
        # The tempa CLI's `policy.decision`: a policy's reason, which can quote the command (TEMPA-259).
        "decision_reason",
        # The tempa CLI's `work.item`: an issue's title and link and the branch's name, which can name a
        # customer or what is being built (#648). The issue's key stays.
        "title",
        "url",
        "branch",
        # An error message a coding agent reports (Claude Code's `api_error` and failed `tool_result`): it can
        # quote a path, a command or the model's words (#648). A yes or no is kept, see `FLAG_KEYS`.
        "error",
    }
)
"""What tools saw and did. Kept only when the repo's profile turns on `log_tool_details`."""

FLAG_KEYS = frozenset({"error"})
"""Tool-detail keys kept whatever the opt-in when their value is a yes or no (the tempa CLI's hook events say
`error: true`): only a message needs `log_tool_details`."""

NAME_LIST_KEYS = frozenset({"mcp_servers"})
"""Codex's `codex.conversation_starts`: the MCP servers it has. Only names that look like a server's name are
kept, whatever else a version sends there (a URL, a command, its arguments or environment; #648)."""

SERVER_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""A name as Codex's `[mcp_servers.<name>]` takes it: no dots, slashes, colons, spaces or `=`."""

_SEGMENT = (
    r"(?:[A-Za-z0-9][A-Za-z0-9._+-]{0,63}|<script>)(?: [a-z][a-z0-9_-]{0,30}){0,2}"
    r"(?: path:(?:absolute|home|outside-repo|repo-relative))?"
)
_MCP_NAME = r"[A-Za-z0-9_.-]{1,64}"
SHAPE = re.compile(rf"mcp:{_MCP_NAME}(?:/{_MCP_NAME})?:{_MCP_NAME}|{_SEGMENT}(?: [+] {_SEGMENT}){{0,2}}")
"""The tempa CLI's `command_shape` on an ask (#679, client/src/hook/command-shape.ts): a program with at most
two subcommands and a path class, up to three of them; `mcp:<server>:<tool>`; or a tool's name. Never an
argument, a value, a URL or a file name: anything else is dropped, whatever the CLI sends. The collector's
backstop drops a value outside it too (deploy/otel-collector/config.yaml; no backslash, so it reads the same
there)."""
TOOL_USE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
"""A harness's id for one tool call: an opaque token."""

FORMAT_KEYS = {"command_shape": SHAPE, "tool_use_id": TOOL_USE_ID}
"""Listed keys kept only when their value has this format: a client cannot put anything else in them."""

RAW_KEYS = frozenset(
    {
        # Claude Code's raw API bodies (OTEL_LOG_RAW_API_BODIES): prompts and tool details together.
        "body",
        "body_ref",
    }
)
"""Prompts and tool details in one value. Kept only when the repo's profile turns on both."""

CONTENT_KEYS = PROMPT_KEYS | TOOL_DETAIL_KEYS | RAW_KEYS
"""Everything ingest may drop; the collector's backstop drops the same keys unless `tempa.content` is true."""

Attributes = RepeatedCompositeFieldContainer[KeyValue]


@dataclass(frozen=True)
class Scrubber:
    claims: TelemetryClaims
    salt: bytes
    unlisted: Counter[str] = field(default_factory=Counter)
    """The names of the attributes dropped because the public page does not list them, and how often."""

    def _withheld(self, kv: KeyValue) -> bool:
        """Content the repo's profile did not opt in to, whatever the client sent (#590)."""
        key, prompts, tools = kv.key, self.claims.prompts, self.claims.tool_details
        if key in FLAG_KEYS and kv.value.WhichOneof("value") == "bool_value":
            return False
        if key in PROMPT_KEYS:
            return not prompts
        if key in TOOL_DETAIL_KEYS:
            return not tools
        return key in RAW_KEYS and not (prompts and tools)

    def _value(self, kv: KeyValue) -> AnyValue | None:
        """What is kept of a listed attribute's value; None drops the attribute."""
        if kv.key in PSEUDONYMISED_KEYS:
            raw = _scalar(kv.value)
            return None if raw is None else AnyValue(string_value=pseudonymise(self.salt, raw))
        if kv.key in NAME_LIST_KEYS:
            return _names_only(kv.value)
        if kv.key in FORMAT_KEYS:
            ok = kv.value.WhichOneof("value") == "string_value" and FORMAT_KEYS[kv.key].fullmatch(
                kv.value.string_value
            )
            return kv.value if ok else None
        return kv.value

    def attributes(self, attrs: Attributes) -> None:
        kept: list[KeyValue] = []
        for kv in attrs:
            if kv.key.startswith(TEMPA_PREFIX) or self._withheld(kv):
                continue
            if kv.key not in LISTED_KEYS:
                self.unlisted[kv.key] += 1
                continue
            value = self._value(kv)
            if value is not None:
                kept.append(KeyValue(key=kv.key, value=value))
        del attrs[:]
        attrs.extend(kept)

    def stamp(self, resource: Resource, retention_days: int) -> None:
        self.attributes(resource.attributes)
        c = self.claims
        service = next(
            (_scalar(kv.value) or "" for kv in resource.attributes if kv.key == "service.name"), ""
        )
        stamped = {
            "tempa.harness": harness_of(service) or "",
            "tempa.tenant": c.tenant,
            "tempa.node": c.node,
            "tempa.node_path": c.node_path,
            "tempa.team": c.team,
            "tempa.profile_version": c.profile_version,
            "tempa.device": c.sub,
            "tempa.user": pseudonymise(self.salt, c.user),
            "tempa.content": "true" if c.prompts or c.tool_details else "false",
            "tempa.retention_days": str(retention_days),
            "tempa.work_board": c.work_board,
        }
        resource.attributes.extend(
            KeyValue(key=k, value=AnyValue(string_value=v)) for k, v in stamped.items() if v
        )


def _scalar(value: AnyValue) -> str | None:
    kind = value.WhichOneof("value")
    if kind == "string_value":
        return value.string_value or None
    if kind in ("int_value", "double_value", "bool_value"):
        return str(getattr(value, kind))
    return None


def _names_only(value: AnyValue) -> AnyValue | None:
    """The server names in a comma-separated string or a list of strings, in the same shape; None when there
    are none, or the value has another shape."""
    kind = value.WhichOneof("value")
    if kind == "string_value":
        names = [n for part in value.string_value.split(",") if SERVER_NAME.fullmatch(n := part.strip())]
        return AnyValue(string_value=", ".join(names)) if names else None
    if kind != "array_value":
        return None
    strings = (v.string_value.strip() for v in value.array_value.values if v.HasField("string_value"))
    kept = [AnyValue(string_value=n) for n in strings if SERVER_NAME.fullmatch(n)]
    return AnyValue(array_value=ArrayValue(values=kept)) if kept else None


def process_logs(request: ExportLogsServiceRequest, scrubber: Scrubber) -> None:
    retention = scrubber.claims.retention.events_days
    for resource_logs in request.resource_logs:
        scrubber.stamp(resource_logs.resource, retention)
        for scope_logs in resource_logs.scope_logs:
            scrubber.attributes(scope_logs.scope.attributes)
            for record in scope_logs.log_records:
                scrubber.attributes(record.attributes)
                if record.body.HasField("kvlist_value"):
                    scrubber.attributes(record.body.kvlist_value.values)


def process_metrics(request: ExportMetricsServiceRequest, scrubber: Scrubber) -> None:
    retention = scrubber.claims.retention.aggregates_days
    for resource_metrics in request.resource_metrics:
        scrubber.stamp(resource_metrics.resource, retention)
        for scope_metrics in resource_metrics.scope_metrics:
            scrubber.attributes(scope_metrics.scope.attributes)
            for metric in scope_metrics.metrics:
                for attrs in _point_attributes(metric):
                    scrubber.attributes(attrs)


def process_traces(request: ExportTraceServiceRequest, scrubber: Scrubber) -> None:
    """Spans (GitHub Copilot exports spans and metrics, no logs; TEMPA-165): kept as long as events."""
    retention = scrubber.claims.retention.events_days
    for resource_spans in request.resource_spans:
        scrubber.stamp(resource_spans.resource, retention)
        for scope_spans in resource_spans.scope_spans:
            scrubber.attributes(scope_spans.scope.attributes)
            for span in scope_spans.spans:
                scrubber.attributes(span.attributes)
                for event in span.events:
                    scrubber.attributes(event.attributes)
                for link in span.links:
                    scrubber.attributes(link.attributes)


def _point_attributes(metric: Metric) -> Iterator[Attributes]:
    """Every attribute list below a metric: data points and their exemplars."""
    kind = metric.WhichOneof("data")
    if kind == "summary":
        for summary in metric.summary.data_points:
            yield summary.attributes
        return
    points: Iterable[NumberDataPoint | HistogramDataPoint | ExponentialHistogramDataPoint]
    if kind == "gauge":
        points = metric.gauge.data_points
    elif kind == "sum":
        points = metric.sum.data_points
    elif kind == "histogram":
        points = metric.histogram.data_points
    elif kind == "exponential_histogram":
        points = metric.exponential_histogram.data_points
    else:
        return
    for point in points:
        yield point.attributes
        for exemplar in point.exemplars:
            yield exemplar.filtered_attributes
