import asyncio
import gzip
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from google.protobuf import json_format
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue, KeyValueList

from tempa_api.config import Settings, get_settings
from tempa_api.main import create_app
from tempa_api.telemetry import __main__ as mint_cli
from tempa_api.telemetry import codec
from tempa_api.telemetry import routes as telemetry_routes
from tempa_api.telemetry.forwarder import ForwardError, get_forwarder
from tempa_api.telemetry.harness import harness_of
from tempa_api.telemetry.processing import (
    Attributes,
    Scrubber,
    process_logs,
    process_metrics,
    process_traces,
)
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tempa_api.telemetry.token import AUDIENCE, InvalidTokenError, Retention, mint, verify
from tests import telemetry_samples as s

EMAIL = "Jane.Doe@Example.com"
SALT = tenant_salt(s.PSEUDONYM_SECRET, "devleaps")


def attrs(kvs: Attributes) -> dict[str, str]:
    return {kv.key: _text(kv.value) for kv in kvs}


def _text(value: AnyValue) -> str:
    kind = value.WhichOneof("value")
    return str(getattr(value, kind)) if kind else ""


# Tokens


def test_token_round_trip() -> None:
    c = s.claims(content=True)
    got = verify(s.token(c), secret=s.TOKEN_SECRET, issuer=s.ISSUER)
    assert got == c


@pytest.mark.parametrize(
    ("secret", "issuer"),
    [("another-secret-that-is-long-enough-000000", s.ISSUER), (s.TOKEN_SECRET, "https://evil.test")],
)
def test_token_rejects_wrong_secret_or_issuer(secret: str, issuer: str) -> None:
    with pytest.raises(InvalidTokenError):
        verify(s.token(s.claims()), secret=secret, issuer=issuer)


def test_token_rejects_expired() -> None:
    old = mint(s.claims(), secret=s.TOKEN_SECRET, issuer=s.ISSUER, now=datetime.now(UTC) - timedelta(hours=2))
    with pytest.raises(InvalidTokenError):
        verify(old, secret=s.TOKEN_SECRET, issuer=s.ISSUER)


def test_token_lifetime_is_capped() -> None:
    with pytest.raises(ValueError):
        mint(s.claims(), secret=s.TOKEN_SECRET, issuer=s.ISSUER, ttl=timedelta(days=2))
    now = datetime.now(UTC)
    payload = s.claims().model_dump() | {
        "iss": s.ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + timedelta(days=30),
    }
    forged = jwt.encode(payload, s.TOKEN_SECRET, algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        verify(forged, secret=s.TOKEN_SECRET, issuer=s.ISSUER)


def test_token_rejects_missing_claims() -> None:
    now = datetime.now(UTC)
    payload = {"sub": "d1", "iss": s.ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + timedelta(minutes=5)}
    with pytest.raises(InvalidTokenError):
        verify(jwt.encode(payload, s.TOKEN_SECRET, algorithm="HS256"), secret=s.TOKEN_SECRET, issuer=s.ISSUER)


def test_retention_bounds() -> None:
    assert Retention().events_days == 90
    assert Retention().aggregates_days == 396
    with pytest.raises(ValueError):
        Retention(events_days=0)


# Pseudonyms


def test_pseudonym_is_stable_normalised_and_per_tenant() -> None:
    a = pseudonymise(SALT, "jane.doe@example.com")
    assert a == pseudonymise(SALT, "  Jane.Doe@Example.COM ")
    assert len(a) == 32
    assert a != pseudonymise(tenant_salt(s.PSEUDONYM_SECRET, "other-tenant"), "jane.doe@example.com")
    assert a != pseudonymise(tenant_salt("another-master-secret", "devleaps"), "jane.doe@example.com")
    assert "jane" not in a


# Processing


def scrubber(content: bool = False) -> Scrubber:
    return Scrubber(claims=s.claims(content=content), salt=SALT)


def test_logs_are_stamped_pseudonymised_and_content_dropped() -> None:
    request = s.claude_code_logs("sess-1", EMAIL)
    process_logs(request, scrubber())

    resource = attrs(request.resource_logs[0].resource.attributes)
    assert resource["service.name"] == "claude-code"
    assert resource["tempa.tenant"] == "devleaps"
    assert resource["tempa.node"] == "team-platform"
    assert resource["tempa.node_path"] == "devleaps.opco-nl.dept-delivery.team-platform"
    assert resource["tempa.team"] == "team-platform"
    assert resource["tempa.profile_version"] == "cfg-abc123"
    assert resource["tempa.device"] == "device-1"
    assert resource["tempa.user"] == pseudonymise(SALT, "user-1")
    assert resource["tempa.content"] == "false"
    assert resource["tempa.retention_days"] == "90"

    prompt, decision, api = (attrs(r.attributes) for r in request.resource_logs[0].scope_logs[0].log_records)
    assert prompt["user.email"] == pseudonymise(SALT, EMAIL)
    assert prompt["user.account_uuid"] == pseudonymise(SALT, "8d0c5d3e-1111-2222-3333-444455556666")
    assert prompt["organization.id"] == "org-1"
    assert prompt["session.id"] == "sess-1"
    assert prompt["prompt_length"] == "44"
    assert "prompt" not in prompt
    assert "prompt_text" not in prompt
    assert "tool_parameters" not in decision
    assert decision["decision"] == "accept"
    assert api["cost_usd"] == "0.42"
    for record in (prompt, decision, api):
        assert not any(k.startswith("tempa.") for k in record)
    assert s.SECRET_PROMPT not in request.SerializeToString().decode(errors="ignore")
    assert EMAIL.lower() not in request.SerializeToString().decode(errors="ignore").lower()


def test_gemini_logs_lose_their_email_and_content() -> None:
    request = s.gemini_logs("sess-g")
    process_logs(request, scrubber())
    records = [attrs(r.attributes) for r in request.resource_logs[0].scope_logs[0].log_records]
    for record in records:
        assert record["user.email"] == pseudonymise(SALT, s.GEMINI_EMAIL)
        for key in ("prompt", "function_args", "request_text", "response_text"):
            assert key not in record
    prompt, tool, _request, response = records
    assert prompt["prompt_length"] == "12"
    assert (tool["function_name"], tool["decision"]) == ("run_shell_command", "accept")
    assert response["input_token_count"] == "100"
    text = request.SerializeToString().decode(errors="ignore")
    assert s.SECRET_PROMPT not in text and "secrets.env" not in text and s.GEMINI_EMAIL not in text


CODEX_EXPORT = Path(__file__).parent / "fixtures" / "codex-otel-logs.json"


def test_a_real_codex_export_loses_its_personal_data_and_content() -> None:
    """TEMPA-149: what Codex CLI 0.157.1 exported (made fictional): every event carries the email, the account
    and the host, and `codex.tool_result` the command and its output even with `log_user_prompt` off."""
    request = codec.decode(CODEX_EXPORT.read_bytes(), "json", ExportLogsServiceRequest())
    process_logs(request, scrubber())
    resource = attrs(request.resource_logs[0].resource.attributes)
    assert resource["tempa.harness"] == "codex"
    assert resource["host.name"] == pseudonymise(SALT, "dev-laptop")
    records = [attrs(r.attributes) for r in request.resource_logs[0].scope_logs[0].log_records]
    by_event = {r["event.name"]: r for r in records}
    assert set(by_event) >= {
        "codex.conversation_starts",
        "codex.user_prompt",
        "codex.sse_event",
        "codex.tool_decision",
        "codex.tool_result",
    }
    for record in records:
        for key in ("prompt", "arguments", "output", "content"):
            assert key not in record
    session_events = [r for r in records if r["event.name"] != "codex.agent_communication"]
    assert {r["user.email"] for r in session_events} == {pseudonymise(SALT, "dev@example.com")}
    assert all(r["conversation.id"] for r in session_events)
    # What the views read (deploy/clickhouse/views.sql): tokens per response, cached ones inside the input.
    tokens = by_event["codex.sse_event"]
    assert tokens["event.kind"] == "response.completed"
    assert 0 < int(tokens["cached_token_count"]) <= int(tokens["input_token_count"])
    assert by_event["codex.tool_decision"]["decision"] == "approved"
    text = request.SerializeToString().decode(errors="ignore")
    assert "dev@example.com" not in text and "Command blocked" not in text


def test_content_is_kept_when_the_node_opted_in() -> None:
    request = s.claude_code_logs("sess-1", EMAIL)
    process_logs(request, scrubber(content=True))
    prompt = attrs(request.resource_logs[0].scope_logs[0].log_records[0].attributes)
    assert prompt["prompt"] == s.SECRET_PROMPT
    assert prompt["user.email"] == pseudonymise(SALT, EMAIL)
    assert attrs(request.resource_logs[0].resource.attributes)["tempa.content"] == "true"


def _prompt_and_tool(request: ExportLogsServiceRequest) -> tuple[dict[str, str], dict[str, str]]:
    prompt, decision, _api = (attrs(r.attributes) for r in request.resource_logs[0].scope_logs[0].log_records)
    return prompt, decision


def test_prompt_text_needs_the_prompt_opt_in_of_the_repo_profile() -> None:
    """#590: a repo whose profile turns on tool details only must not export prompts, even when the laptop
    sends them (an older CLI switched prompt logging on for every repo)."""
    request = s.claude_code_logs("sess-1", EMAIL)
    process_logs(request, Scrubber(claims=s.claims(prompts=False, tool_details=True), salt=SALT))
    prompt, decision = _prompt_and_tool(request)
    assert "prompt" not in prompt and "prompt_text" not in prompt
    assert prompt["prompt_length"] == "44"
    assert decision["tool_parameters"] == '{"bash_command":"git push --force"}'
    assert s.SECRET_PROMPT not in request.SerializeToString().decode(errors="ignore")
    assert attrs(request.resource_logs[0].resource.attributes)["tempa.content"] == "true"


def test_tool_details_need_the_tool_detail_opt_in_of_the_repo_profile() -> None:
    request = s.claude_code_logs("sess-1", EMAIL)
    process_logs(request, Scrubber(claims=s.claims(prompts=True, tool_details=False), salt=SALT))
    prompt, decision = _prompt_and_tool(request)
    assert prompt["prompt"] == s.SECRET_PROMPT
    assert "tool_parameters" not in decision
    assert decision["tool_name"] == "Bash"


def test_a_decision_reason_needs_the_tool_detail_opt_in_of_the_repo_profile() -> None:
    """TEMPA-259: a policy's reason can quote the command, so it is a tool detail: kept only when the repo's
    profile turns on `log_tool_details`, whatever the CLI sends. The rest of the decision stays."""

    def decision(tool_details: bool) -> dict[str, str]:
        request = s.tempa_logs("sess-1", reason="force pushes are blocked")
        process_logs(request, Scrubber(claims=s.claims(tool_details=tool_details), salt=SALT))
        return attrs(request.resource_logs[0].scope_logs[0].log_records[0].attributes)

    dropped, kept = decision(False), decision(True)
    assert "decision_reason" not in dropped
    assert dropped["decision"] == "deny" and dropped["tool_name"] == "Bash"
    assert kept["decision_reason"] == "force pushes are blocked"


def ask_attributes(command_shape: str, tool_use_id: str | None = "toolu_01Abc") -> dict[str, str]:
    request = s.ask_logs("sess-1", command_shape, policy_ids=["github"], tool_use_id=tool_use_id)
    process_logs(request, Scrubber(claims=s.claims(tool_details=False), salt=SALT))
    return attrs(request.resource_logs[0].scope_logs[0].log_records[0].attributes)


@pytest.mark.parametrize(
    "shape",
    [
        "gh api",
        "git push",
        "gh pr merge",
        "kubectl get path:absolute",
        "cat path:home",
        "<script> path:repo-relative",
        "git add + git commit + git push",
        "mcp:github:create_issue",
        "mcp:tempa/company-docs:fetch",
        "Write path:outside-repo",
        "WebFetch",
        "shell",
    ],
)
def test_an_ask_keeps_its_rule_and_command_shape_whatever_the_opt_ins(shape: str) -> None:
    """#679: the shape is no tool detail: kept without `log_tool_details`, with the rule (policy ids)."""
    kept = ask_attributes(shape)
    assert kept["command_shape"] == shape
    assert kept["decision"] == "ask" and kept["tool_name"] == "Bash" and "github" in kept["policy_ids"]
    assert kept["tool_use_id"] == "toolu_01Abc"


@pytest.mark.parametrize(
    "sent",
    [
        "gh api repos/acme-example/billing",
        "curl https://api.example.com/v1",
        "cat /Users/jane/acme/invoices.csv",
        "rm invoices.csv",
        "git commit -m fix",
        "git push --force",
        "terraform apply -var=password=hunter2",
        "mcp:github:create_issue title=ACME outage",
        "a + b + c + d",
        "kubectl get path:/etc",
        "",
        "x" * 300,
    ],
)
def test_an_ask_keeps_no_argument_whatever_the_cli_sends(sent: str) -> None:
    """A command shape with an argument, a value, a URL or a file name is dropped at ingest, not trimmed."""
    kept = ask_attributes(sent)
    assert "command_shape" not in kept
    assert kept["decision"] == "ask"


def test_a_tool_use_id_is_kept_only_as_an_opaque_token() -> None:
    assert "tool_use_id" not in ask_attributes("gh api", tool_use_id="toolu_01 rm -rf /")
    assert ask_attributes("gh api", tool_use_id="exec-019a3c1e-7b2d")["tool_use_id"] == "exec-019a3c1e-7b2d"


def test_raw_bodies_need_both_opt_ins() -> None:
    def kept(prompts: bool, tool_details: bool) -> bool:
        record = KeyValue(key="body", value=AnyValue(string_value="raw"))
        holder = ExportLogsServiceRequest().resource_logs.add().scope_logs.add().log_records.add()
        holder.attributes.append(record)
        Scrubber(claims=s.claims(prompts=prompts, tool_details=tool_details), salt=SALT).attributes(
            holder.attributes
        )
        return "body" in attrs(holder.attributes)

    assert (kept(True, False), kept(False, True), kept(True, True)) == (False, False, True)


def test_a_token_with_only_the_old_content_claim_keeps_no_content() -> None:
    """Tokens minted before #590 said `content: true` for prompts or tool details alike; they are short-lived,
    and until they expire ingest keeps neither (fail closed) rather than guess which one the repo wanted."""
    legacy = s.claims(content=True, prompts=False, tool_details=False)
    request = s.claude_code_logs("sess-1", EMAIL)
    process_logs(request, Scrubber(claims=legacy, salt=SALT))
    prompt, decision = _prompt_and_tool(request)
    assert "prompt" not in prompt and "tool_parameters" not in decision
    assert attrs(request.resource_logs[0].resource.attributes)["tempa.content"] == "false"


def test_old_tokens_without_the_split_claims_verify_as_no_content() -> None:
    old = jwt.encode(
        {
            "sub": "device-1",
            "tenant": "devleaps",
            "user": "user-1",
            "node": "team-platform",
            "content": True,
            "iss": s.ISSUER,
            "aud": AUDIENCE,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(hours=1),
        },
        s.TOKEN_SECRET,
        algorithm="HS256",
    )
    claims = verify(old, secret=s.TOKEN_SECRET, issuer=s.ISSUER)
    assert (claims.prompts, claims.tool_details) == (False, False)


def test_structured_bodies_are_scrubbed() -> None:
    request = s.tempa_logs("sess-1")
    record = request.resource_logs[0].scope_logs[0].log_records[0]
    record.body.CopyFrom(
        AnyValue(
            kvlist_value=KeyValueList(
                values=[
                    KeyValue(key="prompt", value=AnyValue(string_value="secret")),
                    KeyValue(key="user.email", value=AnyValue(string_value=EMAIL)),
                ]
            )
        )
    )
    process_logs(request, scrubber())
    assert attrs(record.body.kvlist_value.values) == {"user.email": pseudonymise(SALT, EMAIL)}


UNLISTED = "zz.new_harness_field"
"""An attribute a new harness version might send that the public page does not list (#648)."""
UNLISTED_VALUE = "zz-a-value-only-the-new-field-holds"


def unlisted_kv() -> KeyValue:
    return KeyValue(key=UNLISTED, value=AnyValue(string_value=UNLISTED_VALUE))


def test_an_unlisted_log_attribute_is_dropped_everywhere_and_counted() -> None:
    """Only what the public page lists is kept (#648): resource, scope, record and structured body alike."""
    request = s.claude_code_logs("sess-1", EMAIL)
    resource_logs = request.resource_logs[0]
    resource_logs.resource.attributes.append(unlisted_kv())
    scope_logs = resource_logs.scope_logs[0]
    scope_logs.scope.attributes.append(unlisted_kv())
    for record in scope_logs.log_records:
        record.attributes.append(unlisted_kv())
    body = scope_logs.log_records[0].body
    body.CopyFrom(AnyValue(kvlist_value=KeyValueList(values=[unlisted_kv()])))
    records = len(scope_logs.log_records)
    scrub = scrubber(content=True)
    process_logs(request, scrub)
    assert UNLISTED not in attrs(resource_logs.resource.attributes)
    assert UNLISTED not in attrs(scope_logs.scope.attributes)
    assert all(UNLISTED not in attrs(record.attributes) for record in scope_logs.log_records)
    assert attrs(body.kvlist_value.values) == {}
    assert UNLISTED_VALUE not in request.SerializeToString().decode(errors="ignore")
    assert scrub.unlisted == {UNLISTED: 2 + records + 1}


def test_an_unlisted_metric_attribute_is_dropped_and_counted() -> None:
    request = s.claude_code_metrics("sess-1", EMAIL)
    points = [p for m in request.resource_metrics[0].scope_metrics[0].metrics for p in m.sum.data_points]
    for point in points:
        point.attributes.append(unlisted_kv())
        point.exemplars.add(filtered_attributes=[unlisted_kv()])
    scrub = scrubber()
    process_metrics(request, scrub)
    assert all(UNLISTED not in attrs(point.attributes) for point in points)
    assert all(UNLISTED not in attrs(e.filtered_attributes) for point in points for e in point.exemplars)
    assert scrub.unlisted == {UNLISTED: 2 * len(points)}


def test_an_unlisted_span_attribute_is_dropped_and_counted() -> None:
    request = s.copilot_traces("conv-1", EMAIL)
    spans = request.resource_spans[0].scope_spans[0].spans
    for span in spans:
        span.attributes.append(unlisted_kv())
        span.events.add(name="event", attributes=[unlisted_kv()])
        span.links.add(trace_id=span.trace_id, span_id=span.span_id, attributes=[unlisted_kv()])
    scrub = scrubber()
    process_traces(request, scrub)
    for span in spans:
        assert UNLISTED not in attrs(span.attributes)
        assert all(UNLISTED not in attrs(event.attributes) for event in span.events)
        assert all(UNLISTED not in attrs(link.attributes) for link in span.links)
    assert scrub.unlisted == {UNLISTED: 3 * len(spans)}


def test_withheld_content_and_client_tempa_keys_are_not_counted_as_unlisted() -> None:
    """Content and `tempa.*` are listed on the page; dropping them is the opt-in rule, not a new field."""
    request = s.claude_code_logs("sess-1", EMAIL)
    scrub = scrubber()
    process_logs(request, scrub)
    assert scrub.unlisted == {}


def test_metrics_are_stamped_and_pseudonymised() -> None:
    request = s.claude_code_metrics("sess-1", EMAIL)
    process_metrics(request, scrubber())
    resource = attrs(request.resource_metrics[0].resource.attributes)
    assert resource["tempa.tenant"] == "devleaps"
    assert resource["tempa.retention_days"] == "396"
    for metric in request.resource_metrics[0].scope_metrics[0].metrics:
        for point in metric.sum.data_points:
            a = attrs(point.attributes)
            assert a["user.email"] == pseudonymise(SALT, EMAIL)
            assert "tempa.device" not in a


def test_spans_are_stamped_pseudonymised_and_content_dropped() -> None:
    """GitHub Copilot exports GenAI spans (TEMPA-165): the same rules as logs, with the events retention."""
    request = s.copilot_traces("conv-1", EMAIL)
    process_traces(request, scrubber())
    resource = attrs(request.resource_spans[0].resource.attributes)
    assert resource["tempa.tenant"] == "devleaps"
    assert resource["tempa.device"] == "device-1"
    assert resource["tempa.retention_days"] == "90"
    agent, chat, tool = (attrs(span.attributes) for span in request.resource_spans[0].scope_spans[0].spans)
    assert agent["user.email"] == pseudonymise(SALT, EMAIL)
    assert chat["gen_ai.usage.input_tokens"] == "1500"
    assert "gen_ai.input.messages" not in chat
    assert tool["gen_ai.tool.name"] == "bash"
    assert "gen_ai.tool.call.arguments" not in tool
    assert s.SECRET_PROMPT not in request.SerializeToString().decode(errors="ignore")


def test_copilot_permission_spans_keep_the_decision() -> None:
    """Copilot CLI 1.0's `permission` spans (TEMPA-199) carry a decision and no content: tool_decisions
    reads them."""
    request = s.copilot_permission_traces("conv-1")
    process_traces(request, scrubber())
    resource = attrs(request.resource_spans[0].resource.attributes)
    assert resource["tempa.harness"] == "copilot"
    _, permission = (attrs(span.attributes) for span in request.resource_spans[0].scope_spans[0].spans)
    assert permission == {
        "gen_ai.conversation.id": "conv-1",
        "github.copilot.permission.kind": "hook",
        "github.copilot.permission.tool_name": "bash",
        "github.copilot.permission.result": "denied-no-approval-rule-and-could-not-request-from-user",
    }


def test_span_content_is_kept_when_the_node_opted_in() -> None:
    request = s.copilot_traces("conv-1", EMAIL)
    request.resource_spans[0].scope_spans[0].spans[2].events.add(
        name="tool.result", attributes=s.kvs({"gen_ai.tool.call.result": "ok", "user.email": EMAIL})
    )
    process_traces(request, scrubber(content=True))
    spans = request.resource_spans[0].scope_spans[0].spans
    assert attrs(spans[1].attributes)["gen_ai.input.messages"] == s.SECRET_PROMPT
    assert attrs(spans[2].events[0].attributes) == {
        "gen_ai.tool.call.result": "ok",
        "user.email": pseudonymise(SALT, EMAIL),
    }


def test_a_forged_tenant_attribute_never_reaches_clickhouse() -> None:
    """TEMPA-129 (threat model T-CH-1): a device of `devleaps` that writes `tempa.tenant=acme` (or any other
    `tempa.*` key) anywhere in its batch, logs, metrics or spans, cannot place rows in acme's view: the row
    policies read the resource's `tempa.tenant`, and only the token's value is left."""
    forged = [
        KeyValue(key="tempa.tenant", value=AnyValue(string_value="acme")),
        KeyValue(key="tempa.retention_days", value=AnyValue(string_value="3650")),
    ]
    logs = s.claude_code_logs("sess-1", EMAIL)
    resource_logs = logs.resource_logs[0]
    resource_logs.resource.attributes.extend(forged)
    resource_logs.scope_logs[0].scope.attributes.extend(forged)
    for record in resource_logs.scope_logs[0].log_records:
        record.attributes.extend(forged)
    metrics = s.claude_code_metrics("sess-1", EMAIL)
    metrics.resource_metrics[0].resource.attributes.extend(forged)
    for metric in metrics.resource_metrics[0].scope_metrics[0].metrics:
        for point in metric.sum.data_points:
            point.attributes.extend(forged)
    traces = s.copilot_traces("conv-1", EMAIL)
    resource_spans = traces.resource_spans[0]
    resource_spans.resource.attributes.extend(forged)
    resource_spans.scope_spans[0].scope.attributes.extend(forged)
    for span in resource_spans.scope_spans[0].spans:
        span.attributes.extend(forged)
        span.events.add(name="forged", attributes=forged)
        span.links.add(attributes=forged)

    process_logs(logs, scrubber())
    process_metrics(metrics, scrubber())
    process_traces(traces, scrubber())

    for resource in (resource_logs.resource, metrics.resource_metrics[0].resource, resource_spans.resource):
        tenants = [_text(kv.value) for kv in resource.attributes if kv.key == "tempa.tenant"]
        assert tenants == ["devleaps"]
        assert attrs(resource.attributes)["tempa.retention_days"] in ("90", "396")
    for request in (logs, metrics, traces):
        assert "acme" not in request.SerializeToString().decode(errors="ignore")


def test_the_tenants_own_retention_is_stamped() -> None:
    """TEMPA-054: the token's retention (the tenant's settings) drives the per-row TTL attribute."""
    c = s.claims().model_copy(update={"retention": Retention(events_days=30, aggregates_days=200)})
    logs, metrics = s.claude_code_logs("sess-1", EMAIL), s.claude_code_metrics("sess-1", EMAIL)
    process_logs(logs, Scrubber(claims=c, salt=SALT))
    process_metrics(metrics, Scrubber(claims=c, salt=SALT))
    assert attrs(logs.resource_logs[0].resource.attributes)["tempa.retention_days"] == "30"
    assert attrs(metrics.resource_metrics[0].resource.attributes)["tempa.retention_days"] == "200"


@pytest.mark.parametrize(
    ("service", "harness"),
    [
        ("claude-code", "claude-code"),
        ("claude-code-vscode", "claude-code"),
        ("codex_cli_rs", "codex"),
        ("codex", "codex"),
        ("gemini-cli", "gemini-cli"),
        ("github-copilot", "copilot"),
        ("copilot", "copilot"),
        ("Copilot", "copilot"),
        ("tempa-cli", None),
        ("codexian", None),
        ("", None),
        ("unknown_service:node", None),
    ],
)
def test_the_harness_comes_from_the_service_name(service: str, harness: str | None) -> None:
    """TEMPA-136: a harness's own telemetry gets tempa.harness; the CLI's events name it per record."""
    assert harness_of(service) == harness
    request = s.claude_code_logs("sess-1", EMAIL)
    resource = request.resource_logs[0].resource
    for kv in resource.attributes:
        if kv.key == "service.name":
            kv.value.string_value = service
    resource.attributes.append(KeyValue(key="tempa.harness", value=AnyValue(string_value="spoofed")))
    process_logs(request, scrubber())
    assert attrs(resource.attributes).get("tempa.harness") == harness


def test_metrics_get_the_harness_too() -> None:
    request = s.claude_code_metrics("sess-1", EMAIL)
    process_metrics(request, scrubber())
    assert attrs(request.resource_metrics[0].resource.attributes)["tempa.harness"] == "claude-code"


def test_every_harness_sample_is_stamped_with_its_harness() -> None:
    for logs, harness in ((s.gemini_logs("g"), "gemini-cli"), (s.codex_logs("c"), "codex")):
        process_logs(logs, scrubber())
        assert attrs(logs.resource_logs[0].resource.attributes)["tempa.harness"] == harness
    for metrics, harness in (
        (s.gemini_metrics("g"), "gemini-cli"),
        (s.copilot_metrics(), "copilot"),
        (s.copilot_histogram_metrics("p"), "copilot"),
    ):
        process_metrics(metrics, scrubber())
        assert attrs(metrics.resource_metrics[0].resource.attributes)["tempa.harness"] == harness
    cli = s.tempa_logs("p", harness="copilot")
    process_logs(cli, scrubber())
    assert "tempa.harness" not in attrs(cli.resource_logs[0].resource.attributes)
    record = attrs(cli.resource_logs[0].scope_logs[0].log_records[0].attributes)
    assert record["harness"] == "copilot"


def test_optional_claims_are_not_stamped() -> None:
    c = s.claims().model_copy(update={"team": None, "profile_version": None, "node_path": None})
    request = s.tempa_logs("sess-1")
    process_logs(request, Scrubber(claims=c, salt=SALT))
    resource = attrs(request.resource_logs[0].resource.attributes)
    assert "tempa.team" not in resource
    assert "tempa.profile_version" not in resource
    assert resource["tempa.node"] == "team-platform"


# Codec


def test_gzip_bomb_is_refused() -> None:
    bomb = gzip.compress(b"\0" * (codec.MAX_BODY_BYTES + 10))
    with pytest.raises(codec.PayloadTooLargeError):
        codec.decompress(bomb, "gzip")


def test_json_hex_ids_are_converted() -> None:
    payload = {
        "resourceLogs": [
            {
                "scopeLogs": [
                    {
                        "logRecords": [
                            {"traceId": "5b8efff798038103d269b633813fc60c", "spanId": "eee19b7ec3c1b174"}
                        ]
                    }
                ]
            }
        ]
    }
    message = codec.decode(json.dumps(payload).encode(), "json", ExportLogsServiceRequest())
    record = message.resource_logs[0].scope_logs[0].log_records[0]
    assert record.trace_id.hex() == "5b8efff798038103d269b633813fc60c"
    assert record.span_id.hex() == "eee19b7ec3c1b174"


# Routes


class FakeForwarder:
    def __init__(self, status: int = 200, fail: bool = False) -> None:
        self.status = status
        self.fail = fail
        self.calls: list[tuple[str, bytes]] = []

    async def forward(self, path: str, payload: bytes) -> int:
        if self.fail:
            raise ForwardError("connection refused")
        self.calls.append((path, payload))
        return self.status


def configured_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "public_url": s.ISSUER + "/",
        "telemetry_token_secret": s.TOKEN_SECRET,
        "telemetry_pseudonym_secret": s.PSEUDONYM_SECRET,
    }
    return Settings.model_validate(values | overrides)


def ingest_client(forwarder: FakeForwarder, settings: Settings | None = None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings or configured_settings()
    app.dependency_overrides[get_forwarder] = lambda: forwarder
    return TestClient(app)


def auth(content: bool = False) -> dict[str, str]:
    return {"Authorization": f"Bearer {s.token(s.claims(content=content))}"}


PROTO = {"Content-Type": codec.PROTOBUF}


def test_ingest_logs_protobuf() -> None:
    forwarder = FakeForwarder()
    body = s.claude_code_logs("sess-1", EMAIL).SerializeToString()
    response = ingest_client(forwarder).post("/v1/otlp/v1/logs", content=body, headers=auth() | PROTO)
    assert response.status_code == 200
    assert response.headers["content-type"] == codec.PROTOBUF
    [(path, payload)] = forwarder.calls
    assert path == "/v1/logs"
    forwarded = ExportLogsServiceRequest.FromString(payload)
    resource = attrs(forwarded.resource_logs[0].resource.attributes)
    assert resource["tempa.device"] == "device-1"
    assert resource["tempa.tenant"] == "devleaps"
    record = attrs(forwarded.resource_logs[0].scope_logs[0].log_records[0].attributes)
    assert record["user.email"] == pseudonymise(SALT, EMAIL)
    assert "prompt" not in record


def test_ingest_counts_unlisted_attributes_per_tenant_without_their_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#648: an attribute the public page does not list is not forwarded; its name is counted per tenant and
    logged so a new harness field is noticed, its value never."""
    forwarder = FakeForwarder()
    request = s.claude_code_logs("sess-1", EMAIL)
    records = request.resource_logs[0].scope_logs[0].log_records
    for record in records:
        record.attributes.append(unlisted_kv())
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: configured_settings()
    app.dependency_overrides[get_forwarder] = lambda: forwarder
    with caplog.at_level(logging.WARNING, logger="tempa_api.telemetry.unlisted"):
        response = TestClient(app).post(
            "/v1/otlp/v1/logs", content=request.SerializeToString(), headers=auth() | PROTO
        )
    assert response.status_code == 200
    [(_, payload)] = forwarder.calls
    forwarded = ExportLogsServiceRequest.FromString(payload)
    for record in forwarded.resource_logs[0].scope_logs[0].log_records:
        assert UNLISTED not in attrs(record.attributes)
    assert app.state.unlisted_attributes.of("devleaps") == {UNLISTED: len(records)}
    assert UNLISTED in caplog.text and "tenant=devleaps" in caplog.text
    assert UNLISTED_VALUE not in caplog.text


def test_ingest_metrics_gzip() -> None:
    forwarder = FakeForwarder()
    body = gzip.compress(s.claude_code_metrics("sess-1", EMAIL).SerializeToString())
    headers = auth() | PROTO | {"Content-Encoding": "gzip"}
    response = ingest_client(forwarder).post("/v1/otlp/v1/metrics", content=body, headers=headers)
    assert response.status_code == 200
    [(path, payload)] = forwarder.calls
    assert path == "/v1/metrics"
    forwarded = ExportMetricsServiceRequest.FromString(payload)
    assert attrs(forwarded.resource_metrics[0].resource.attributes)["tempa.retention_days"] == "396"


def test_ingest_traces_json() -> None:
    """Copilot sends spans, as OTLP/JSON unless told otherwise (TEMPA-165)."""
    forwarder = FakeForwarder()
    body = json_format.MessageToJson(s.copilot_traces("conv-1", EMAIL))
    headers = auth() | {"Content-Type": "application/json"}
    response = ingest_client(forwarder).post("/v1/otlp/v1/traces", content=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    [(path, payload)] = forwarder.calls
    assert path == "/v1/traces"
    forwarded = ExportTraceServiceRequest.FromString(payload)
    assert attrs(forwarded.resource_spans[0].resource.attributes)["tempa.tenant"] == "devleaps"
    assert len(forwarded.resource_spans[0].scope_spans[0].spans) == 3


def test_ingest_traces_requires_a_valid_token() -> None:
    body = s.copilot_traces("conv-1", EMAIL).SerializeToString()
    response = ingest_client(FakeForwarder()).post("/v1/otlp/v1/traces", content=body, headers=PROTO)
    assert response.status_code == 401


def test_ingest_json() -> None:
    forwarder = FakeForwarder()
    body = json_format.MessageToJson(s.tempa_logs("sess-1"))
    headers = auth() | {"Content-Type": "application/json; charset=utf-8"}
    response = ingest_client(forwarder).post("/v1/otlp/v1/logs", content=body, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(codec.JSON)
    assert response.json() == {}
    forwarded = ExportLogsServiceRequest.FromString(forwarder.calls[0][1])
    assert attrs(forwarded.resource_logs[0].resource.attributes)["tempa.node"] == "team-platform"


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer not-a-jwt"}],
)
def test_ingest_requires_a_valid_token(headers: dict[str, str]) -> None:
    forwarder = FakeForwarder()
    body = s.tempa_logs("sess-1").SerializeToString()
    response = ingest_client(forwarder).post("/v1/otlp/v1/logs", content=body, headers=headers | PROTO)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert forwarder.calls == []


def test_a_chunked_body_is_refused_while_it_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """TEMPA-235: without Content-Length the size was only checked after the whole body was in memory."""
    monkeypatch.setattr(codec, "MAX_BODY_BYTES", 1000)

    def chunks() -> Iterator[bytes]:
        for _ in range(100):
            yield b"x" * 100

    client = ingest_client(FakeForwarder())
    response = client.post("/v1/otlp/v1/logs", content=chunks(), headers=auth() | PROTO)
    assert response.status_code == 413
    assert "content-length" not in {k.lower() for k in response.request.headers}

    # The reading itself stops at the limit: the rest of the stream is never taken in.
    received: list[int] = []

    async def receive() -> dict[str, Any]:
        received.append(1)
        return {"type": "http.request", "body": b"x" * 100, "more_body": len(received) < 100}

    request = Request({"type": "http", "method": "POST", "headers": []}, receive)
    with pytest.raises(codec.PayloadTooLargeError):
        asyncio.run(telemetry_routes._bounded_body(request))
    assert len(received) == 11


def test_ingest_rejects_bad_requests() -> None:
    client = ingest_client(FakeForwarder())
    url = "/v1/otlp/v1/logs"
    assert client.post(url, content=b"x", headers=auth() | {"Content-Type": "text/plain"}).status_code == 415
    assert client.post(url, content=b"\xff\xff\xff", headers=auth() | PROTO).status_code == 400
    assert client.post(url, content=b"{", headers=auth() | {"Content-Type": codec.JSON}).status_code == 400
    too_big = auth() | PROTO | {"Content-Length": str(codec.MAX_BODY_BYTES + 1)}
    assert client.post(url, content=b"", headers=too_big).status_code == 413
    brotli = auth() | PROTO | {"Content-Encoding": "br"}
    assert client.post(url, content=b"", headers=brotli).status_code == 415


def test_ingest_unconfigured_is_unavailable() -> None:
    client = ingest_client(FakeForwarder(), Settings(public_url=s.ISSUER))
    response = client.post("/v1/otlp/v1/logs", content=b"", headers=auth() | PROTO)
    assert response.status_code == 503


@pytest.mark.parametrize(
    ("forwarder", "status"), [(FakeForwarder(fail=True), 503), (FakeForwarder(502), 503)]
)
def test_ingest_collector_down_is_retryable(forwarder: FakeForwarder, status: int) -> None:
    body = s.tempa_logs("sess-1").SerializeToString()
    response = ingest_client(forwarder).post("/v1/otlp/v1/logs", content=body, headers=auth() | PROTO)
    assert response.status_code == status
    assert response.headers["retry-after"] == "5"


def test_ingest_collector_rejection_is_not_retried() -> None:
    body = s.tempa_logs("sess-1").SerializeToString()
    response = ingest_client(FakeForwarder(400)).post(
        "/v1/otlp/v1/logs", content=body, headers=auth() | PROTO
    )
    assert response.status_code == 400


def test_discovery_points_clients_at_the_ingest_path() -> None:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings()
    assert TestClient(app).get("/.well-known/tempa.json").json()["otel_endpoint"].endswith("/v1/otlp")


def test_mint_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(mint_cli, "get_settings", configured_settings)
    args = ["--tenant", "devleaps", "--user", "u1", "--node", "team-platform", "--device", "d1", "--content"]
    assert mint_cli.main(args) == 0
    claims = verify(capsys.readouterr().out.strip(), secret=s.TOKEN_SECRET, issuer=s.ISSUER)
    assert claims.sub == "d1"
    assert claims.content is True
    monkeypatch.setattr(mint_cli, "get_settings", Settings)
    assert mint_cli.main(args) == 1
