"""The six fields ingest used to keep as they arrived (#648): what the founder decided for each.

- `repo` (the tempa CLI's remote in `render.drift`) is replaced by a code per tenant, like a person's address;
- an agent's `error` message and a work item's `title`, `url` and `branch` are tool details: kept only when
  the repo's profile turns on `log_tool_details` (the token's `tool_details`). A yes or no in `error` stays;
- Codex's `mcp_servers` keeps server names only.
"""

import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue, KeyValueList

from tempa_api.telemetry.processing import Scrubber, process_logs
from tempa_api.telemetry.pseudonym import pseudonymise, tenant_salt
from tests import telemetry_samples as s

EMAIL = "jane.doe@example.com"
SALT = tenant_salt(s.PSEUDONYM_SECRET, "devleaps")
ACME_SALT = tenant_salt(s.PSEUDONYM_SECRET, "acme")


def records(request: ExportLogsServiceRequest) -> list[dict[str, AnyValue]]:
    return [
        {kv.key: kv.value for kv in record.attributes}
        for resource_logs in request.resource_logs
        for scope_logs in resource_logs.scope_logs
        for record in scope_logs.log_records
    ]


def ingest(
    request: ExportLogsServiceRequest, *, tool_details: bool = False, tenant: str = "devleaps"
) -> list[dict[str, AnyValue]]:
    salt = tenant_salt(s.PSEUDONYM_SECRET, tenant)
    claims = s.claims(tenant=tenant, tool_details=tool_details)
    process_logs(request, Scrubber(claims=claims, salt=salt))
    return records(request)


def text(request: ExportLogsServiceRequest) -> str:
    return request.SerializeToString().decode(errors="ignore")


# --- repo: a code per tenant ---


@pytest.mark.parametrize("tool_details", [False, True])
def test_the_repo_remote_is_replaced_by_a_code(tool_details: bool) -> None:
    request = s.drift_logs("sess-1")
    [drift] = ingest(request, tool_details=tool_details)
    assert drift["repo"].string_value == pseudonymise(SALT, s.REMOTE)
    assert drift["files"].int_value == 2
    assert "acme-example" not in text(request)


def test_the_repo_code_is_stable_in_a_tenant_and_differs_across_tenants() -> None:
    [first] = ingest(s.drift_logs("sess-1"))
    [again] = ingest(s.drift_logs("sess-2", repo=f"  {s.REMOTE.upper()} "))
    [other_repo] = ingest(s.drift_logs("sess-3", repo="github.com/acme-example/shop"))
    [acme] = ingest(s.drift_logs("sess-4"), tenant="acme")
    assert first["repo"] == again["repo"]
    assert first["repo"] != other_repo["repo"]
    assert acme["repo"].string_value == pseudonymise(ACME_SALT, s.REMOTE)
    assert acme["repo"] != first["repo"]


# --- work item title, url and branch: tool details ---


def test_without_tool_details_a_work_item_keeps_its_key_but_not_its_title_url_or_branch() -> None:
    request = s.work_logs("sess-1", "Devleaps/tempa#292")
    item, build, deliver = ingest(request, tool_details=False)
    assert {"title", "url", "branch"} & set(item) == set()
    assert item["key"].string_value == "Devleaps/tempa#292"
    assert (item["tracker"].string_value, item["source"].string_value) == ("github", "prompt")
    assert build["step"].string_value == "develop" and deliver["sub_step"].string_value == "merged"
    assert "Integration item" not in text(request) and "292-integration-item" not in text(request)


def test_with_tool_details_a_work_item_keeps_its_title_url_and_branch() -> None:
    [item, _, _] = ingest(s.work_logs("sess-1", "Devleaps/tempa#292"), tool_details=True)
    assert item["title"].string_value == "Integration item"
    assert item["url"].string_value == "https://github.com/Devleaps/tempa/issues/292"
    assert item["branch"].string_value == "292-integration-item"


# --- error: the message is a tool detail, the yes or no is not ---


def test_without_tool_details_an_error_message_is_dropped() -> None:
    request = s.claude_code_error_logs("sess-1", EMAIL)
    api_error, tool_result = ingest(request, tool_details=False)
    assert "error" not in api_error and "error" not in tool_result
    assert api_error["model"].string_value == "claude-opus-5-5"
    assert tool_result["success"].string_value == "false"
    assert s.SECRET_ERROR not in text(request)


def test_with_tool_details_an_error_message_is_kept() -> None:
    api_error, tool_result = ingest(s.claude_code_error_logs("sess-1", EMAIL), tool_details=True)
    assert api_error["error"].string_value == tool_result["error"].string_value == s.SECRET_ERROR


@pytest.mark.parametrize("tool_details", [False, True])
def test_whether_something_failed_is_kept_either_way(tool_details: bool) -> None:
    """The tempa CLI's hook events (Antigravity) say `error: true` or `false`: no message, so always kept."""
    by_event = {
        r["event.name"].string_value: r
        for r in ingest(s.antigravity_logs("sess-1"), tool_details=tool_details)
    }
    assert by_event["hook.tool_result"]["error"].WhichOneof("value") == "bool_value"
    assert by_event["hook.tool_result"]["error"].bool_value is True
    assert by_event["hook.turn_end"]["error"].bool_value is False


# --- Codex mcp_servers: names only ---


@pytest.mark.parametrize("tool_details", [False, True])
def test_codex_mcp_servers_keep_server_names_only(tool_details: bool) -> None:
    sent = (
        "tempa, company-docs, https://mcp.example.com/sse, npx -y @acme/server, API_KEY=s3cr3t, /usr/bin/srv"
    )
    request = s.codex_start_logs("conv-1", sent)
    [start] = ingest(request, tool_details=tool_details)
    assert start["mcp_servers"].string_value == "tempa, company-docs"
    for leaked in ("mcp.example.com", "npx", "@acme", "s3cr3t", "/usr/bin"):
        assert leaked not in text(request)


def test_codex_mcp_servers_names_as_a_list() -> None:
    [start] = ingest(s.codex_start_logs("conv-1", ["tempa", "https://mcp.example.com/sse", "docs_2"]))
    assert [v.string_value for v in start["mcp_servers"].array_value.values] == ["tempa", "docs_2"]


@pytest.mark.parametrize("sent", ["", "https://mcp.example.com/sse", "node server.js --token abc"])
def test_codex_mcp_servers_without_a_name_are_dropped(sent: str) -> None:
    [start] = ingest(s.codex_start_logs("conv-1", sent))
    assert "mcp_servers" not in start
    assert start["model"].string_value == "gpt-5-codex"


def test_codex_mcp_servers_of_another_shape_are_dropped() -> None:
    request = s.codex_start_logs("conv-1", "tempa")
    record = request.resource_logs[0].scope_logs[0].log_records[0]
    [kv] = [kv for kv in record.attributes if kv.key == "mcp_servers"]
    config = KeyValue(key="tempa", value=AnyValue(string_value="npx srv"))
    kv.value.CopyFrom(AnyValue(kvlist_value=KeyValueList(values=[config])))
    [start] = ingest(request)
    assert "mcp_servers" not in start
    assert "npx srv" not in text(request)
