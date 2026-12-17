"""The public page "What Tempa collects" (TEMPA-292) lists what reaches ClickHouse, from the code.

The page's data is `web/src/lib/collected.json`. These tests derive the fields from the code and fail when one
reaches ClickHouse without being on the page: ingest's scrub lists and stamp (`telemetry/processing.py`), the
collector's content backstop (`deploy/otel-collector/config.yaml`), the attributes our own queries read
(`deploy/clickhouse/views.sql`, the ClickHouse store's SQL), the tempa CLI's events
(docs/telemetry.md) and every recorded or sample export (`tests/telemetry_samples.py`,
`tests/fixtures/codex-otel-logs.json`) after ingest. The real pipeline does the same against ClickHouse in
`tests/integration/test_otel_pipeline.py`.

The page's file is also ingest's allowlist (#648): `telemetry/listed.py` is generated from it here, and ingest
drops every attribute it does not list.
"""

import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import InstrumentationScope, KeyValue
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord, ResourceLogs, ScopeLogs
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    Metric,
    NumberDataPoint,
    ResourceMetrics,
    ScopeMetrics,
    Sum,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span

from tempa_api.config import Settings
from tempa_api.telemetry import codec
from tempa_api.telemetry.listed import LISTED_KEYS
from tempa_api.telemetry.processing import (
    PROMPT_KEYS,
    PSEUDONYMISED_KEYS,
    RAW_KEYS,
    TOOL_DETAIL_KEYS,
    Scrubber,
    process_logs,
    process_metrics,
    process_traces,
)
from tempa_api.telemetry.token import Retention, TelemetryClaims
from tests import telemetry_samples as s

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "web" / "src" / "lib" / "collected.json"
COLLECTOR = REPO / "deploy" / "otel-collector" / "config.yaml"
TELEMETRY_DOC = REPO / "docs" / "telemetry.md"
CATALOGUE = REPO / "modules" / "cloud" / "tempa_cloud" / "plans" / "catalogue.yaml"
"""The cloud module's plan catalogue (TEMPA-325); the public core has none to compare with."""
CODEX_EXPORT = Path(__file__).parent / "fixtures" / "codex-otel-logs.json"
LISTED_MODULE = REPO / "api" / "tempa_api" / "telemetry" / "listed.py"

KEPT = {"always", "pseudonymised", "log_prompts", "log_tool_details", "both"}


def page() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(PAGE.read_text())
    return data


def listed(kept: str | None = None, group: str | None = None) -> set[str]:
    return {
        field["key"]
        for g in page()["groups"]
        if (kept is None or g["kept"] == kept) and (group is None or g["id"] == group)
        for field in g["fields"]
    }


def missing(keys: set[str]) -> list[str]:
    return sorted(keys - listed())


# --- ingest and the collector -------------------------------------------------------------------------------


def test_every_group_says_how_its_fields_are_kept() -> None:
    groups = page()["groups"]
    assert {g["kept"] for g in groups} <= KEPT
    assert all(g["title"] and g["summary"] and g["fields"] for g in groups)
    assert all(f["what"].strip() for g in groups for f in g["fields"])


def test_no_field_is_listed_twice() -> None:
    counts = Counter(f["key"] for g in page()["groups"] for f in g["fields"])
    assert [key for key, n in counts.items() if n > 1] == []


def test_every_listed_key_is_a_plain_attribute_name() -> None:
    """The keys go into generated Python and log lines: letters, digits, dots, dashes and underscores only."""
    assert [key for key in listed() if not re.fullmatch(r"[A-Za-z0-9_.\-]+", key)] == []


def listed_module(keys: set[str]) -> str:
    lines = "".join(f'        "{key}",\n' for key in sorted(keys))
    return (
        '"""Every attribute key the public page "What Tempa collects" lists: all that ingest keeps (#648).\n'
        "\n"
        "Generated from web/src/lib/collected.json by api/tests/test_collected_page.py. Do not edit:\n"
        "change that file and run the test, which rewrites this one.\n"
        '"""\n'
        "\n"
        f"LISTED_KEYS = frozenset(\n    {{\n{lines}    }}\n)\n"
    )


def test_ingest_keeps_exactly_what_the_page_lists() -> None:
    """Ingest's allowlist is generated from the page's file, so the two cannot drift: when the page changes,
    this test rewrites `telemetry/listed.py` and fails once. Commit the rewritten file."""
    expected = listed_module(listed())
    if LISTED_MODULE.read_text() != expected:
        LISTED_MODULE.write_text(expected)
        pytest.fail(
            f"{LISTED_MODULE.relative_to(REPO)} was out of date with {PAGE.relative_to(REPO)}: rewritten"
        )
    assert listed() == LISTED_KEYS


def everything_listed() -> list[KeyValue]:
    """Every listed key a client may send (not the `tempa.*` ones ingest stamps), each with a value."""
    return s.kvs({key: "x" for key in sorted(listed()) if not key.startswith("tempa.")})


def test_every_listed_attribute_survives_ingest() -> None:
    """With the content opt-ins on, nothing on the page is dropped from any attribute list (#648)."""
    sent = {kv.key for kv in everything_listed()}
    scope = InstrumentationScope(attributes=everything_listed())
    logs = ExportLogsServiceRequest(
        resource_logs=[
            ResourceLogs(
                resource=Resource(attributes=everything_listed()),
                scope_logs=[ScopeLogs(scope=scope, log_records=[LogRecord(attributes=everything_listed())])],
            )
        ]
    )
    point = NumberDataPoint(attributes=everything_listed(), as_int=1)
    metrics = ExportMetricsServiceRequest(
        resource_metrics=[
            ResourceMetrics(
                resource=Resource(attributes=everything_listed()),
                scope_metrics=[
                    ScopeMetrics(scope=scope, metrics=[Metric(name="m", sum=Sum(data_points=[point]))])
                ],
            )
        ]
    )
    span = Span(name="s", attributes=everything_listed())
    span.events.add(name="e", attributes=everything_listed())
    traces = ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=Resource(attributes=everything_listed()),
                scope_spans=[ScopeSpans(scope=scope, spans=[span])],
            )
        ]
    )
    scrubber = Scrubber(claims=s.claims(content=True), salt=b"salt")
    process_logs(logs, scrubber)
    process_metrics(metrics, scrubber)
    process_traces(traces, scrubber)
    assert scrubber.unlisted == {}
    resource_logs, resource_metrics = logs.resource_logs[0], metrics.resource_metrics[0]
    lists = [
        resource_logs.resource.attributes,
        resource_logs.scope_logs[0].scope.attributes,
        resource_logs.scope_logs[0].log_records[0].attributes,
        resource_metrics.scope_metrics[0].metrics[0].sum.data_points[0].attributes,
        traces.resource_spans[0].scope_spans[0].spans[0].attributes,
        traces.resource_spans[0].scope_spans[0].spans[0].events[0].attributes,
    ]
    for attrs in lists:
        assert sent - _keys(attrs) == set()


def test_the_content_groups_are_exactly_what_ingest_drops() -> None:
    """A key added to a scrub list, or taken off it, changes what the page must say is off by default."""
    assert listed("log_prompts") == PROMPT_KEYS
    assert listed("log_tool_details") == TOOL_DETAIL_KEYS
    assert listed("both") == RAW_KEYS


def test_the_pseudonymised_group_is_exactly_what_ingest_replaces() -> None:
    assert listed("pseudonymised") == PSEUDONYMISED_KEYS
    assert "repo" in PSEUDONYMISED_KEYS  # #648: the remote names a customer or a project


def test_every_attribute_tempa_stamps_is_listed() -> None:
    claims = TelemetryClaims(
        sub="device-1",
        tenant="devleaps",
        user="user-1",
        node="team-platform",
        node_path="devleaps.team-platform",
        team="team-platform",
        profile_version="cfg-1",
        content=True,
        prompts=True,
        tool_details=True,
        retention=Retention(events_days=90, aggregates_days=396),
        work_board="named",
    )
    resource = Resource(attributes=s.kvs({"service.name": "claude-code"}))
    Scrubber(claims=claims, salt=b"salt").stamp(resource, 90)
    stamped = {kv.key for kv in resource.attributes if kv.key.startswith("tempa.")}
    assert stamped == listed(group="stamped")


def collector_content_keys() -> set[str]:
    """The keys the collector's `transform/content` deletes again unless `tempa.content` is true."""
    config = yaml.safe_load(COLLECTOR.read_text())
    statements = config["processors"]["transform/content"]
    keys: set[str] = set()
    for statement in statements["log_statements"] + statements["trace_statements"]:
        if "IsMatch(" in statement:
            continue  # a format guard (an ask's command shape, #679), not content: test_telemetry_deploy.py
        alternatives = re.search(r'"\^\((.+?)\)\$"', statement)
        single = re.match(r'delete_key\(\w+\.attributes, "([^"]+)"\)', statement)
        assert alternatives or single, statement
        keys |= (
            set(alternatives.group(1).split("|")) if alternatives else {single.group(1)} if single else set()
        )
    return keys


def test_the_collectors_content_backstop_drops_only_fields_listed_as_off_by_default() -> None:
    content = listed("log_prompts") | listed("log_tool_details") | listed("both")
    assert collector_content_keys() <= content


# --- what the views and the CLI use -------------------------------------------------------------------------


ATTRIBUTE_READ = re.compile(r"\b[A-Za-z_]*[Aa]ttributes\['([^']+)'\]")
"""A read of one attribute from a ClickHouse map column (`LogAttributes`, `ResourceAttributes`, the views'
`attributes`), as the views and tempa-api's queries write it."""


def query_files() -> list[Path]:
    """Every file that may hold a ClickHouse query of ours: the views, and every SQL and Python file of
    tempa-api (the ClickHouse store's `sql/*.sql` and its inline SQL), not its tests."""
    api = REPO / "api"
    files = [*sorted((REPO / "deploy" / "clickhouse").glob("*.sql"))]
    for path in sorted([*api.rglob("*.sql"), *api.rglob("*.py")]):
        parts = path.relative_to(api).parts
        if parts[0] not in {"tests", ".venv"} and "__pycache__" not in parts:
            files.append(path)
    return files


def attributes_read() -> dict[str, set[str]]:
    """Each attribute our own queries read, with the files that read it."""
    read: dict[str, set[str]] = {}
    for path in query_files():
        for key in ATTRIBUTE_READ.findall(path.read_text()):
            read.setdefault(key, set()).add(str(path.relative_to(REPO)))
    return read


def test_the_readers_are_found() -> None:
    readers = set().union(*attributes_read().values())
    assert {
        "deploy/clickhouse/views.sql",
        "api/tempa_api/telemetry_store/clickhouse/sql/item_events.sql",
        "api/tempa_api/telemetry_store/clickhouse/sql/my_decisions.sql",
        "api/tempa_api/telemetry_store/clickhouse/store.py",
    } <= readers
    assert {"tool_name", "status_code", "decision_reason", "tempa.user"} <= set(attributes_read())


def test_every_attribute_our_queries_read_is_listed() -> None:
    """Ingest drops what the page does not list (#648), so a view or query that reads an unlisted attribute
    silently gets an empty string: list the field in web/src/lib/collected.json, or stop reading it."""
    read = attributes_read()
    assert {key: sorted(read[key]) for key in missing(set(read))} == {}


def cli_event_attributes() -> set[str]:
    """The attributes in docs/telemetry.md's table of the tempa CLI's events: the first name in backticks of
    each item, once remarks in parentheses are gone."""
    lines = TELEMETRY_DOC.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if re.match(r"\|\s*Event\s*\|\s*Attributes\s*\|", line))
    keys: set[str] = set()
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        cell = line.split("|")[2]
        while (shorter := re.sub(r"\([^()]*\)", "", cell)) != cell:
            cell = shorter
        for item in re.split(r"[,;]", cell):
            if found := re.search(r"`([^`]+)`", item):
                keys.add(found.group(1))
    return keys


def test_every_attribute_of_tempas_own_events_is_listed() -> None:
    attributes = cli_event_attributes()
    assert {"decision", "policy_ids", "key", "title", "termination_reason"} <= attributes
    # The OTLP record adds these to every event (client/src/telemetry/events.ts).
    assert missing(attributes | {"event.name", "session.id", "harness"}) == []


# --- what reaches ClickHouse --------------------------------------------------------------------------------


def _keys(attrs: Any) -> set[str]:
    return {kv.key for kv in attrs if isinstance(kv, KeyValue)}


def log_keys(request: ExportLogsServiceRequest) -> Iterator[str]:
    for resource_logs in request.resource_logs:
        yield from _keys(resource_logs.resource.attributes)
        for scope_logs in resource_logs.scope_logs:
            yield from _keys(scope_logs.scope.attributes)
            for record in scope_logs.log_records:
                yield from _keys(record.attributes)


def metric_keys(request: ExportMetricsServiceRequest) -> Iterator[str]:
    for resource_metrics in request.resource_metrics:
        yield from _keys(resource_metrics.resource.attributes)
        for scope_metrics in resource_metrics.scope_metrics:
            yield from _keys(scope_metrics.scope.attributes)
            for metric in scope_metrics.metrics:
                for points in (
                    metric.sum.data_points,
                    metric.gauge.data_points,
                    metric.histogram.data_points,
                ):
                    for point in points:
                        yield from _keys(point.attributes)


def trace_keys(request: ExportTraceServiceRequest) -> Iterator[str]:
    for resource_spans in request.resource_spans:
        yield from _keys(resource_spans.resource.attributes)
        for scope_spans in resource_spans.scope_spans:
            yield from _keys(scope_spans.scope.attributes)
            for span in scope_spans.spans:
                yield from _keys(span.attributes)
                for event in span.events:
                    yield from _keys(event.attributes)


def after_ingest() -> tuple[set[str], Counter[str]]:
    """Every attribute key of every sample and recorded export once ingest let it through, with the content
    opt-ins on, so content keys reach ClickHouse too; and what ingest dropped as not listed."""
    scrubber = Scrubber(claims=s.claims(content=True), salt=b"salt")
    logs = [
        s.claude_code_logs("sess", s.GEMINI_EMAIL),
        s.tempa_logs("sess", "claude-code", "denied by no-force-push"),
        s.antigravity_logs("sess"),
        s.work_logs("sess", "Devleaps/tempa#292"),
        s.drift_logs("sess"),
        s.claude_code_error_logs("sess", s.GEMINI_EMAIL),
        s.gemini_logs("sess"),
        s.codex_logs("sess"),
        s.codex_start_logs("sess", "tempa"),
        codec.decode(CODEX_EXPORT.read_bytes(), "json", ExportLogsServiceRequest()),
    ]
    metrics = [
        s.claude_code_metrics("sess", s.GEMINI_EMAIL),
        s.gemini_metrics("sess"),
        s.copilot_metrics(),
        s.copilot_histogram_metrics("sess"),
    ]
    traces = [s.copilot_traces("conv", s.GEMINI_EMAIL), s.copilot_permission_traces("conv")]
    keys: set[str] = set()
    for log_request in logs:
        process_logs(log_request, scrubber)
        keys.update(log_keys(log_request))
    for metric_request in metrics:
        process_metrics(metric_request, scrubber)
        keys.update(metric_keys(metric_request))
    for trace_request in traces:
        process_traces(trace_request, scrubber)
        keys.update(trace_keys(trace_request))
    return keys, scrubber.unlisted


def test_every_attribute_of_a_recorded_export_is_listed() -> None:
    """A new sample or recorded export that brings an attribute the page does not list fails here, because
    ingest would drop it (#648): add the attribute to web/src/lib/collected.json, with what it holds."""
    reached, dropped = after_ingest()
    assert {"user.email", "prompt", "tempa.user", "conversation.id", "gen_ai.tool.name"} <= reached
    assert sorted(dropped) == [], "ingest drops these attributes: the public page does not list them"
    assert missing(reached) == [], "attributes reach ClickHouse but are not on the public page"


# --- retention ----------------------------------------------------------------------------------------------


def test_the_retention_matches_the_installation_defaults_and_the_plans() -> None:
    retention = page()["retention"]
    defaults = Settings()
    assert retention["events_days"] == defaults.telemetry_retention_events_days
    assert retention["aggregates_days"] == defaults.telemetry_retention_aggregates_days
    if not CATALOGUE.is_file():
        return
    plans = yaml.safe_load(CATALOGUE.read_text())["plans"]
    public = [
        {"id": plan_id, "name": plan["name"], "max_days": plan["entitlements"]["telemetry_retention_days"]}
        for plan_id, plan in plans.items()
        if plan.get("public")
    ]
    assert retention["plans"] == public
