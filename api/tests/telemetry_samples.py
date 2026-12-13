"""Sample OTLP exports shaped like Claude Code's and the tempa CLI's telemetry (docs/telemetry.md)."""

import time
from collections.abc import Mapping
from datetime import timedelta

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, ArrayValue, InstrumentationScope, KeyValue
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord, ResourceLogs, ScopeLogs
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    AggregationTemporality,
    Histogram,
    HistogramDataPoint,
    Metric,
    NumberDataPoint,
    ResourceMetrics,
    ScopeMetrics,
    Sum,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from tempa_api.telemetry.token import TelemetryClaims, mint

TOKEN_SECRET = "test-telemetry-token-secret-0123456789abcdef"
PSEUDONYM_SECRET = "test-pseudonym-secret-0123456789abcdef"  # gitleaks:allow (a test-only secret)
ISSUER = "https://tempa.test"

Value = str | int | float | bool | list[str]


def claims(
    device: str = "device-1",
    *,
    content: bool = False,
    tenant: str = "devleaps",
    prompts: bool | None = None,
    tool_details: bool | None = None,
) -> TelemetryClaims:
    """`content=True` opts in to prompts and tool details unless `prompts` or `tool_details` say otherwise."""
    return TelemetryClaims(
        sub=device,
        tenant=tenant,
        user="user-1",
        node="team-platform",
        node_path="devleaps.opco-nl.dept-delivery.team-platform",
        team="team-platform",
        profile_version="cfg-abc123",
        content=content,
        prompts=content if prompts is None else prompts,
        tool_details=content if tool_details is None else tool_details,
    )


def token(c: TelemetryClaims, ttl: timedelta = timedelta(hours=1)) -> str:
    return mint(c, secret=TOKEN_SECRET, issuer=ISSUER, ttl=ttl)


def any_value(value: Value) -> AnyValue:
    if isinstance(value, bool):
        return AnyValue(bool_value=value)
    if isinstance(value, int):
        return AnyValue(int_value=value)
    if isinstance(value, float):
        return AnyValue(double_value=value)
    if isinstance(value, list):
        return AnyValue(array_value=ArrayValue(values=[AnyValue(string_value=v) for v in value]))
    return AnyValue(string_value=value)


def kvs(values: Mapping[str, Value]) -> list[KeyValue]:
    return [KeyValue(key=k, value=any_value(v)) for k, v in values.items()]


def standard_attributes(session_id: str, email: str) -> dict[str, Value]:
    """Claude Code's standard attributes, plus the `tempa.device` it copies from OTEL_RESOURCE_ATTRIBUTES."""
    return {
        "session.id": session_id,
        "user.email": email,
        "user.account_uuid": "8d0c5d3e-1111-2222-3333-444455556666",
        "user.id": "anon-installation-id",
        "organization.id": "org-1",
        "terminal.type": "iTerm.app",
        "tempa.device": "spoofed-device",
    }


def resource(service: str) -> Resource:
    return Resource(
        attributes=kvs(
            {
                "service.name": service,
                "service.version": "2.1.300",
                "os.type": "darwin",
                "tempa.device": "spoofed-device",
                "tempa.tenant": "spoofed-tenant",
            }
        )
    )


def _now_ns() -> int:
    return time.time_ns()


def claude_code_metrics(session_id: str, email: str) -> ExportMetricsServiceRequest:
    now = _now_ns()
    std = standard_attributes(session_id, email)

    def point(value: float, **extra: Value) -> NumberDataPoint:
        return NumberDataPoint(
            attributes=kvs(std | extra),
            start_time_unix_nano=now - 60_000_000_000,
            time_unix_nano=now,
            as_double=value,
        )

    def counter(name: str, unit: str, points: list[NumberDataPoint]) -> Metric:
        return Metric(
            name=name,
            unit=unit,
            sum=Sum(
                data_points=points,
                aggregation_temporality=AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA,
                is_monotonic=True,
            ),
        )

    model = "claude-opus-5-5"
    metrics = [
        counter("claude_code.session.count", "count", [point(1, start_type="fresh")]),
        counter(
            "claude_code.token.usage",
            "tokens",
            [
                point(1200, type="input", model=model),
                point(300, type="output", model=model),
                point(5000, type="cacheRead", model=model),
                point(800, type="cacheCreation", model=model),
            ],
        ),
        counter("claude_code.cost.usage", "USD", [point(0.42, model=model)]),
        counter("claude_code.active_time.total", "s", [point(95, type="user")]),
        counter("claude_code.lines_of_code.count", "count", [point(40, type="added", model=model)]),
    ]
    return ExportMetricsServiceRequest(
        resource_metrics=[
            ResourceMetrics(
                resource=resource("claude-code"),
                scope_metrics=[
                    ScopeMetrics(
                        scope=InstrumentationScope(name="com.anthropic.claude_code", version="2.1.300"),
                        metrics=metrics,
                    )
                ],
            )
        ]
    )


def _event(name: str, body: str, attributes: Mapping[str, Value]) -> LogRecord:
    now = _now_ns()
    return LogRecord(
        time_unix_nano=now,
        observed_time_unix_nano=now,
        body=AnyValue(string_value=body),
        attributes=kvs({"event.name": name, **attributes}),
    )


def _logs(service: str, scope: str, records: list[LogRecord]) -> ExportLogsServiceRequest:
    return ExportLogsServiceRequest(
        resource_logs=[
            ResourceLogs(
                resource=resource(service),
                scope_logs=[ScopeLogs(scope=InstrumentationScope(name=scope), log_records=records)],
            )
        ]
    )


SECRET_PROMPT = "please refactor the billing module for ACME"


def claude_code_logs(session_id: str, email: str) -> ExportLogsServiceRequest:
    std = standard_attributes(session_id, email)
    return _logs(
        "claude-code",
        "com.anthropic.claude_code.events",
        [
            _event(
                "user_prompt",
                "claude_code.user_prompt",
                std | {"prompt": SECRET_PROMPT, "prompt_text": SECRET_PROMPT, "prompt_length": 44},
            ),
            _event(
                "tool_decision",
                "claude_code.tool_decision",
                std
                | {
                    "tool_name": "Bash",
                    "decision": "accept",
                    "source": "config",
                    "tool_parameters": '{"bash_command":"git push --force"}',
                },
            ),
            _event(
                "api_request",
                "claude_code.api_request",
                std
                | {
                    "model": "claude-opus-5-5",
                    "cost_usd": 0.42,
                    "input_tokens": 1200,
                    "output_tokens": 300,
                    "duration_ms": 2100,
                },
            ),
        ],
    )


def tempa_logs(
    session_id: str, harness: str | None = None, reason: str | None = None
) -> ExportLogsServiceRequest:
    """The CLI's events; from a hook they name their harness (TEMPA-136), a deny its reason (TEMPA-259)."""
    common: dict[str, Value] = {"session.id": session_id, "tempa.device": "spoofed-device"}
    if harness:
        common["harness"] = harness
    said: dict[str, Value] = {"decision_reason": reason} if reason else {}
    return _logs(
        "tempa-cli",
        "tempa",
        [
            _event(
                "policy.decision",
                "policy.decision",
                common
                | {
                    "decision": "deny",
                    "policy_ids": ["no-force-push", "no-secrets"],
                    "bundle_version": "bundle-7",
                    "tool_name": "Bash",
                    "latency_ms": 12,
                }
                | said,
            ),
            _event(
                "profile.synced",
                "profile.synced",
                common | {"profile_version": "cfg-abc123", "changed": True, "duration_ms": 340},
            ),
        ],
    )


def ask_logs(
    session_id: str,
    command_shape: str,
    *,
    policy_ids: list[str] | None = None,
    tool_use_id: str | None = None,
    tool_name: str = "Bash",
    harness: str = "claude-code",
) -> ExportLogsServiceRequest:
    """A Tempa ask as the CLI's hook logs it since #679: with the call's shape and the harness's call id."""
    attributes: dict[str, Value] = {
        "session.id": session_id,
        "harness": harness,
        "decision": "ask",
        "policy_ids": policy_ids if policy_ids is not None else ["github"],
        "bundle_version": "bundle-7",
        "tool_name": tool_name,
        "latency_ms": 9,
        "source": "local",
        "command_shape": command_shape,
    }
    if tool_use_id:
        attributes["tool_use_id"] = tool_use_id
    return _logs("tempa-cli", "tempa", [_event("policy.decision", "policy.decision", attributes)])


def claude_code_answer_logs(
    session_id: str,
    email: str,
    decision: str,
    source: str,
    tool_name: str = "Bash",
    tool_use_id: str | None = None,
) -> ExportLogsServiceRequest:
    """Claude Code's own decision on a call, as its monitoring docs list it ("Tool decision event"): `accept`
    or `reject`, with the `source` that took it: `user_temporary`, `user_permanent`, `user_reject` or
    `user_abort` after its permission prompt, or `config` and `hook` (a PreToolUse or PermissionRequest hook's
    own decision), which are no one's answer. `tool_use_id` is the call's id, the one its hooks get."""
    std = standard_attributes(session_id, email)
    attributes: dict[str, Value] = {"tool_name": tool_name, "decision": decision, "source": source}
    if tool_use_id:
        attributes["tool_use_id"] = tool_use_id
    record = _event("tool_decision", "claude_code.tool_decision", std | attributes)
    return _logs("claude-code", "com.anthropic.claude_code.events", [record])


def codex_answer_logs(
    session_id: str, call_id: str, decision: str, source: str = "User"
) -> ExportLogsServiceRequest:
    """Codex's own decision on a call, as its recorded export has it (fixtures/codex-otel-logs.json): its
    tool's own name (`exec_command`), the call's id (`call_id`), `approved`, `denied` or `abort`."""
    attributes: dict[str, Value] = {
        "conversation.id": session_id,
        "tool_name": "exec_command",
        "tool_namespace": "functions",
        "call_id": call_id,
        "decision": decision,
        "source": source,
    }
    return _logs(
        "codex_cli_rs", "codex_otel", [_event("codex.tool_decision", "codex.tool_decision", attributes)]
    )


def antigravity_logs(session_id: str) -> ExportLogsServiceRequest:
    """An Antigravity turn as the CLI's hook reports it (TEMPA-182, `telemetry-from-hook`): a prompt, two
    model calls, a tool call and its failed result, the end of the turn, and Tempa's decision. Counts and
    names only."""
    common: dict[str, Value] = {"session.id": session_id, "harness": "antigravity"}
    model: dict[str, Value] = {"model": "gemini-3-pro"}
    tool: dict[str, Value] = {"tool_name": "run_command", "tool_kind": "shell"}
    decision: dict[str, Value] = {
        "decision": "allow",
        "policy_ids": [],
        "bundle_version": "b",
        "tool_name": "run_command",
    }
    turn_end: dict[str, Value] = {"error": False, "termination_reason": "model_stop"}
    events: list[tuple[str, dict[str, Value]]] = [
        ("hook.session_start", model | {"harness_version": "1.5.1"}),
        ("hook.prompt", model | {"blocked": False}),
        ("hook.model_call", model | {"invocation": 0}),
        ("hook.tool_call", tool | {"answer": "allow"}),
        ("policy.decision", decision),
        ("hook.tool_result", tool | {"error": True}),
        ("hook.model_call", model | {"invocation": 1}),
        ("hook.turn_end", model | turn_end),
    ]
    return _logs("tempa-cli", "tempa", [_event(name, name, common | extra) for name, extra in events])


REMOTE = "github.com/acme-example/billing"
"""A repository's normalised remote, as the tempa CLI sends it in `render.drift`."""


def drift_logs(session_id: str, repo: str = REMOTE) -> ExportLogsServiceRequest:
    """The CLI's `render.drift`: a sync put Tempa's files back (client/src/telemetry/after-sync.ts)."""
    attributes: dict[str, Value] = {"session.id": session_id, "files": 2, "repo": repo}
    return _logs("tempa-cli", "tempa", [_event("render.drift", "render.drift", attributes)])


SECRET_ERROR = "ENOENT: no such file '/Users/jane/acme-billing/invoices.csv'"
"""An error message a coding agent reports: it can quote a path, a command or a customer's name."""


def claude_code_error_logs(session_id: str, email: str) -> ExportLogsServiceRequest:
    """Claude Code's `api_error` (with its HTTP status code) and a failed `tool_result`, each with its error
    message in `error`."""
    std = standard_attributes(session_id, email)
    return _logs(
        "claude-code",
        "com.anthropic.claude_code.events",
        [
            _event(
                "api_error",
                "claude_code.api_error",
                std
                | {
                    "model": "claude-opus-5-5",
                    "error": SECRET_ERROR,
                    "status_code": "529",
                    "duration_ms": 900,
                },
            ),
            _event(
                "tool_result",
                "claude_code.tool_result",
                std | {"tool_name": "Read", "success": "false", "error": SECRET_ERROR},
            ),
        ],
    )


def codex_start_logs(session_id: str, mcp_servers: Value) -> ExportLogsServiceRequest:
    """Codex's `codex.conversation_starts`, which names the MCP servers it has (names joined by ", ")."""
    attributes: dict[str, Value] = {
        "conversation.id": session_id,
        "model": "gpt-5-codex",
        "mcp_servers": mcp_servers,
    }
    return _logs(
        "codex_cli_rs",
        "codex_otel",
        [_event("codex.conversation_starts", "codex.conversation_starts", attributes)],
    )


def work_logs(
    session_id: str, key: str, seconds_ago: tuple[int, int, int] = (300, 120, 30)
) -> ExportLogsServiceRequest:
    """The CLI's work board events of one session: the item, then develop.build, then deliver.merged."""
    common: dict[str, Value] = {"session.id": session_id}
    item, build, deliver = (
        _event(
            "work.item",
            "work.item",
            common
            | {
                "key": key,
                "tracker": "github",
                "source": "prompt",
                "url": f"https://github.com/{key.replace('#', '/issues/')}",
                "title": "Integration item",
                "branch": "292-integration-item",
            },
        ),
        _event(
            "work.step",
            "work.step",
            common | {"step": "develop", "sub_step": "build", "source": "inferred", "key": key},
        ),
        _event(
            "work.step",
            "work.step",
            common | {"step": "deliver", "sub_step": "merged", "source": "inferred", "key": key},
        ),
    )
    now = _now_ns()
    for record, ago in zip((item, build, deliver), seconds_ago, strict=True):
        record.time_unix_nano = record.observed_time_unix_nano = now - ago * 1_000_000_000
    return _logs("tempa-cli", "tempa", [item, build, deliver])


# --- other harnesses (TEMPA-136), shaped after the vendors' telemetry docs (docs/telemetry.md#harnesses) ---


def _delta_sum(name: str, points: list[NumberDataPoint]) -> Metric:
    return Metric(
        name=name,
        sum=Sum(
            data_points=points,
            aggregation_temporality=AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA,
            is_monotonic=True,
        ),
    )


def _metrics(service: str, scope: str, metrics: list[Metric]) -> ExportMetricsServiceRequest:
    return ExportMetricsServiceRequest(
        resource_metrics=[
            ResourceMetrics(
                resource=resource(service),
                scope_metrics=[ScopeMetrics(scope=InstrumentationScope(name=scope), metrics=metrics)],
            )
        ]
    )


GEMINI_EMAIL = "jane.doe@example.com"


def gemini_logs(session_id: str) -> ExportLogsServiceRequest:
    """Gemini CLI's events (packages/core/src/telemetry/types.ts): every one carries `user.email` when signed
    in, and the content keys `prompt`, `function_args`, `request_text` and `response_text` (TEMPA-156)."""
    common: dict[str, Value] = {
        "session.id": session_id,
        "installation.id": "inst-1",
        "user.email": GEMINI_EMAIL,
    }
    return _logs(
        "gemini-cli",
        "gemini-cli",
        [
            _event(
                "gemini_cli.user_prompt",
                "User prompt.",
                common | {"prompt_length": 12, "prompt": SECRET_PROMPT},
            ),
            _event(
                "gemini_cli.tool_call",
                "Tool call: run_shell_command.",
                common
                | {
                    "function_name": "run_shell_command",
                    "function_args": '{"command":"cat secrets.env"}',
                    "decision": "accept",
                    "success": True,
                },
            ),
            _event(
                "gemini_cli.api_request",
                "API request.",
                common | {"model": "gemini-2.5-pro", "request_text": SECRET_PROMPT},
            ),
            _event(
                "gemini_cli.api_response",
                "API response.",
                common
                | {"model": "gemini-2.5-pro", "response_text": "the secret is 42", "input_token_count": 100},
            ),
        ],
    )


def gemini_metrics(session_id: str) -> ExportMetricsServiceRequest:
    now = _now_ns()

    def point(value: float, **extra: Value) -> NumberDataPoint:
        attributes: dict[str, Value] = {"session.id": session_id, "model": "gemini-2.5-pro"}
        return NumberDataPoint(
            attributes=kvs(attributes | extra),
            start_time_unix_nano=now - 60_000_000_000,
            time_unix_nano=now,
            as_double=value,
        )

    # Gemini's input is the whole prompt, its cached tokens included (promptTokenCount); `tool` is the
    # tool-use prompt, outside it (loggers.ts, types.ts, TEMPA-156).
    tokens = [
        point(100, type="input"),
        point(40, type="output"),
        point(10, type="thought"),
        point(50, type="cache"),
        point(5, type="tool"),
    ]

    def histogram_point(total: float, token_type: str) -> HistogramDataPoint:
        attributes: dict[str, Value] = {
            "session.id": session_id,
            "gen_ai.token.type": token_type,
            "gen_ai.request.model": "gemini-2.5-pro",
        }
        return HistogramDataPoint(
            attributes=kvs(attributes),
            start_time_unix_nano=now - 60_000_000_000,
            time_unix_nano=now,
            count=1,
            sum=total,
            bucket_counts=[0, 1],
            explicit_bounds=[1000.0],
        )

    # Gemini also records input and output as the GenAI semantic-convention histogram: the same tokens again.
    convention = Metric(
        name="gen_ai.client.token.usage",
        unit="{token}",
        histogram=Histogram(
            data_points=[histogram_point(100, "input"), histogram_point(40, "output")],
            aggregation_temporality=AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA,
        ),
    )
    return _metrics("gemini-cli", "gemini-cli", [_delta_sum("gemini_cli.token.usage", tokens), convention])


def codex_logs(session_id: str) -> ExportLogsServiceRequest:
    """Codex names its session `conversation.id` and reports tokens per response in `codex.sse_event`: the
    input count includes the cached tokens, the output count the reasoning tokens (TokenUsage, TEMPA-147)."""
    common: dict[str, Value] = {"conversation.id": session_id, "model": "gpt-5-codex"}
    return _logs(
        "codex_cli_rs",
        "codex_otel",
        [
            _event("codex.user_prompt", "codex.user_prompt", common | {"prompt_length": 20}),
            _event(
                "codex.tool_decision",
                "codex.tool_decision",
                common | {"tool_name": "shell", "decision": "approved", "source": "config"},
            ),
            _event(
                "codex.sse_event",
                "codex.sse_event",
                common
                | {
                    "event.kind": "response.completed",
                    "input_token_count": 200,
                    "output_token_count": 60,
                    "reasoning_token_count": 20,
                    "cached_token_count": 100,
                },
            ),
        ],
    )


COPILOT_MODEL = "gpt-4.1"


def copilot_metrics() -> ExportMetricsServiceRequest:
    """GitHub Copilot CLI 1.0's token counters, in the shape recorded from 1.0.105 (TEMPA-167,
    client/test/fixtures/copilot/otel-export.jsonl): one counter per kind, with the model but no `session.id`.
    The input includes the cached tokens (here 200 read, 50 written), the output the reasoning tokens (20)."""
    now = _now_ns()
    attributes: dict[str, Value] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "github",
        "gen_ai.request.model": COPILOT_MODEL,
        "gen_ai.response.model": COPILOT_MODEL,
        "gen_ai.token.modality": "unknown",
        "server.address": "127.0.0.1",
        "server.port": 18767,
    }

    def counter(kind: str, value: int) -> Metric:
        point = NumberDataPoint(
            attributes=kvs(attributes),
            start_time_unix_nano=now - 60_000_000_000,
            time_unix_nano=now,
            as_int=value,
        )
        return _delta_sum(f"gen_ai.client.inference.usage.{kind}", [point])

    counters = [
        counter("input_tokens", 600),
        counter("output_tokens", 60),
        counter("cache_read.input_tokens", 200),
        counter("cache_write.input_tokens", 50),
        counter("reasoning.output_tokens", 20),
    ]
    return _metrics("github-copilot", "github.copilot", counters)


def copilot_histogram_metrics(session_id: str) -> ExportMetricsServiceRequest:
    """GitHub Copilot's GenAI token usage histogram (semantic conventions) before its CLI 1.0, one point per
    token type, with the session."""
    now = _now_ns()

    def point(total: float, token_type: str) -> HistogramDataPoint:
        attributes: dict[str, Value] = {
            "session.id": session_id,
            "gen_ai.token.type": token_type,
            "gen_ai.request.model": "gpt-5",
        }
        return HistogramDataPoint(
            attributes=kvs(attributes),
            start_time_unix_nano=now - 60_000_000_000,
            time_unix_nano=now,
            count=1,
            sum=total,
            bucket_counts=[0, 1],
            explicit_bounds=[1000.0],
        )

    histogram = Metric(
        name="gen_ai.client.token.usage",
        unit="{token}",
        histogram=Histogram(
            data_points=[point(300, "input"), point(70, "output")],
            aggregation_temporality=AggregationTemporality.AGGREGATION_TEMPORALITY_DELTA,
        ),
    )
    return _metrics("github-copilot", "github-copilot", [histogram])


def copilot_traces(conversation_id: str, email: str) -> ExportTraceServiceRequest:
    """One Copilot agent turn as spans (TEMPA-165), with the span and attribute names of the Copilot CLI
    command reference, "OpenTelemetry monitoring" (invoke_agent, chat, execute_tool; nano AIU on the root)."""
    now = _now_ns()
    trace = bytes.fromhex("5b8efff798038103d269b633813fc60c")

    def span(n: int, name: str, attributes: Mapping[str, Value]) -> Span:
        return Span(
            trace_id=trace,
            span_id=n.to_bytes(8, "big"),
            parent_span_id=b"" if n == 1 else (1).to_bytes(8, "big"),
            name=name,
            start_time_unix_nano=now - 2_000_000_000,
            end_time_unix_nano=now,
            attributes=kvs({"gen_ai.conversation.id": conversation_id, **attributes}),
        )

    spans = [
        span(
            1,
            "invoke_agent",
            {
                "gen_ai.operation.name": "invoke_agent",
                "user.email": email,
                "enduser.pseudo.id": "copilot-user-7",
                "github.copilot.nano_aiu": 2_500_000_000,
                # The turn's tokens, as the CLI 1.0.105 reports them (TEMPA-167): `sessions.tokens`.
                "gen_ai.usage.input_tokens": 600,
                "gen_ai.usage.output_tokens": 60,
                "github.copilot.turn_count": 6,
            },
        ),
        span(
            2,
            "chat claude-sonnet-4.5",
            {
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": "claude-sonnet-4.5",
                "gen_ai.usage.input_tokens": 1500,
                "gen_ai.usage.output_tokens": 200,
                "github.copilot.nano_aiu": 2_500_000_000,
                "gen_ai.input.messages": SECRET_PROMPT,
            },
        ),
        span(
            3,
            "execute_tool bash",
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "bash",
                "gen_ai.tool.call.arguments": '{"command": "make test"}',
            },
        ),
    ]
    resource = Resource(attributes=kvs({"service.name": "github-copilot", "service.version": "1.0.3"}))
    return ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=resource,
                scope_spans=[ScopeSpans(scope=InstrumentationScope(name="github.copilot"), spans=spans)],
            )
        ]
    )


def copilot_permission_traces(conversation_id: str) -> ExportTraceServiceRequest:
    """A call Copilot CLI 1.0.105 denied after Tempa's hook denied it (TEMPA-167): the `execute_tool` span
    with `error.type: denied` and its child `permission` span, which has no `gen_ai.operation.name`."""
    now = _now_ns()
    trace = bytes.fromhex("4bf92f3577b34da6a3ce929d0e0e4736")
    tool = Span(
        trace_id=trace,
        span_id=(11).to_bytes(8, "big"),
        name="execute_tool bash",
        start_time_unix_nano=now - 1_000_000_000,
        end_time_unix_nano=now,
        attributes=kvs(
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.conversation.id": conversation_id,
                "gen_ai.tool.name": "bash",
                "gen_ai.tool.type": "function",
                "error.type": "denied",
            }
        ),
    )
    permission = Span(
        trace_id=trace,
        span_id=(12).to_bytes(8, "big"),
        parent_span_id=(11).to_bytes(8, "big"),
        name="permission",
        start_time_unix_nano=now - 500_000_000,
        end_time_unix_nano=now - 400_000_000,
        attributes=kvs(
            {
                "gen_ai.conversation.id": conversation_id,
                "github.copilot.permission.kind": "hook",
                "github.copilot.permission.tool_name": "bash",
                "github.copilot.permission.result": "denied-no-approval-rule-and-could-not-request-from-user",
            }
        ),
    )
    resource = Resource(attributes=kvs({"service.name": "github-copilot", "service.version": "1.0.105"}))
    return ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=resource,
                scope_spans=[
                    ScopeSpans(scope=InstrumentationScope(name="github.copilot"), spans=[tool, permission])
                ],
            )
        ]
    )
