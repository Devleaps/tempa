"""Tempa MCP server for UI parity (TEMPA-032)."""

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.db.models import AuditLog, ConfigVersion, Device, User
from tempa_api.modules import loader
from tempa_api.routes.kpis import get_telemetry_store
from tempa_api.telemetry_store.clickhouse import ClickHouseStore
from tests.auth_helpers import auth, entra_token

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}

READ_TOOLS = {
    "list_nodes",
    "get_node",
    "list_repos",
    "get_effective_profile",
    "explain_decision",
    "get_kpi",
    "work_now",
    "work_delivered",
    "work_item_log",
    "work_items",
    "list_devices",
    "get_audit",
    "list_config_versions",
    "get_config_version",
    "read_config_version_file",
    "diff_config_versions",
    "list_kill_list",
    "get_guardrails",  # the Guardrails page (gap audit 5.4 step 7)
    "get_asks_report",  # the asks report on the Guardrails page (#679)
    "get_tenant_settings",
    "get_onboarding",
    "list_members",
    "list_view_as",
    "list_tenants",
    "list_all_tenants",
    "get_tenant",
    "export_tenant",
    "tenant_support_view",
    "tenant_effective_profile",
    "list_telemetry_deletions",
    "installation_health",
    "list_domains",
    "list_join_requests",
    "list_tenant_secrets",
    "list_mcp_clients",
    "list_mcp_connections",
    "list_tenant_mcp_connections",  # every member's, for platform owners
    "list_my_mcp_sign_ins",  # TEMPA-283: your own sign-ins to per-user MCP servers
    "list_tenant_mcp_sign_ins",  # counts only, for platform owners
    "get_context",  # the Context page (gap audit step 8): MCP endpoints per node, config.read
    "list_my_devices",  # My devices (TEMPA-277): only your own
    "get_overview",  # what needs attention, per role (TEMPA-276)
    "list_my_decisions",  # My decisions (TEMPA-278): only your own
    "get_my_profile",  # My profile (TEMPA-258): only your own
    "explain_my_decision",
    "list_my_exception_requests",
    "list_exception_requests",  # the requests an approver may decide
    "get_my_notifications",  # your own notification settings (TEMPA-279)
    "get_config_source",
    "list_config_syncs",
    "test_config_source",
    "get_github_app",
    "list_drafts",
    "get_draft",
    "get_draft_file",
    "diff_draft",
    "preview_draft",
    "get_rollout",  # staged rollouts and kill switches (TEMPA-091)
    "get_config_export",  # a version's tree (TEMPA-090)
    # The tree editor (TEMPA-085).
    "get_draft_tree",
    "get_settings_catalogue",
    # The asset editors (TEMPA-086).
    "draft_list_assets",
    "draft_get_asset",
    # The policy editor (TEMPA-087): the test runner only reads.
    "draft_list_policy_bundles",
    "draft_get_policy_file",
    "draft_test_policies",
    # Partner tenants (TEMPA-168).
    # The starter library (TEMPA-117).
    "list_library_packs",
    "get_library_pack",
    "read_library_file",
    # Library pack subscriptions (TEMPA-118).
    "list_subscriptions",
    "get_draft_archive",
    # The library in tempa-web (TEMPA-121): a dry run of subscribe_pack.
    "preview_subscription",
    # Partner content (TEMPA-169).
    # Usage metering (TEMPA-072).
    "get_tenant_usage",
    "list_usage",
    # Cost per tenant (TEMPA-076).
    # Plans (TEMPA-096): the tenant's plan and the public catalogue.
    # Billing (TEMPA-073).
    # The self-serve funnel (TEMPA-108): counts only.
    "operator_search",  # tenants, people and devices across tenants, audited (TEMPA-282)
    # A partner's client's branding (#676): the theme its colours give, nothing saved; the tenant's own.
    "get_tenant_branding",
    # The status page (TEMPA-131); the notification is a draft, nothing is sent.
    "get_status",
    "list_incidents",
    "draft_incident_notification",
    # Audit export, verification and forwarding (TEMPA-133); the export is audited.
    "export_audit_log",
    "verify_audit_log",
    "get_audit_forwarding",
    "get_privacy",  # what the tenant's telemetry keeps per node (TEMPA-292)
    "list_decision_trails",  # the decision trails (#678); audited
    "get_decision_trail",
    "get_trail_timeline",
    "export_trail_timeline",
    "list_session_trails",  # and those of every session; audited
    "find_commit_trail",  # from a commit to its sessions; audited
    "list_trail_checks",  # the check on pull requests
    "get_trail_check",
    "list_git_connections",
    "get_session_trail",
    # The audit log for auditors (TEMPA-275): actors in scope, a range's chain check, an audited export.
    "list_audit_actors",
    "verify_audit_range",
    "export_audit_entries",
}
WRITE_TOOLS = {
    # Config drafts (TEMPA-084): nothing is live until publish_draft.
    "create_draft",
    "put_draft_file",
    "delete_draft_file",
    "rename_draft_file",
    "rebase_draft",
    "upload_config",  # an uploaded package becomes a draft (TEMPA-082)
    "approve_draft",  # an approval of a draft's revision (TEMPA-088); publishing is still a person's call
    "request_exception",  # an exception request (TEMPA-278); asking again returns the open one
    "draft_from_exception_request",  # a draft with a policy exception; nothing is live until published
    "draft_from_ask",  # a tested draft from an asks report suggestion; nothing is live until published
    "export_config",  # a new branch in the config repo, for a pull request (TEMPA-090)
    "open_draft_pull_request",  # a draft as a branch and pull request of a Git tenant (TEMPA-089)
    # The tree editor (TEMPA-085): structured changes to a draft.
    "draft_add_node",
    "draft_update_node",
    "draft_move_node",
    "draft_delete_node",
    "draft_set_setting",
    # The asset editors (TEMPA-086): structured changes to a draft's assets.
    "draft_put_asset",
    "draft_rename_asset",
    "draft_delete_asset",
    # The policy editor (TEMPA-087): structured changes to a draft's policy bundles.
    "draft_put_policy_file",
    "draft_rename_policy_bundle",
    "draft_delete_policy_bundle",
    "invite_member",
    "grant_role",
    "reactivate_tenant",
    "add_domain",
    "approve_join_request",
    # Library pack subscriptions (TEMPA-118): drafts, nothing is live until publish_draft.
    "subscribe_pack",
    "set_pack_proposals",
    "propose_pack_updates",
    # Partner content (TEMPA-169): a new pack version is a proposal in the clients, never live there.
    "start_github_app_install",
    # The status page (TEMPA-131): an incident and its updates add entries, nothing is taken away.
    "create_incident",
    "post_incident_update",
    # Billing (TEMPA-073): a Stripe link for a person to open; nothing is billed until they act.
    # The first-run checklist (TEMPA-106): shown or put away, nothing else changes.
    "dismiss_onboarding",
    # Your own notification settings (TEMPA-279): which mails you get, nothing else changes.
    "set_my_notifications",
    # Importing a tenant from another installation (TEMPA-337): adds one, refused when it exists.
    "import_tenant",
}
"""Writes that add something and take nothing away: not destructive."""
ACTION_TOOLS = {
    "rollback_config",
    "revoke_device",
    "update_tenant_settings",
    "revoke_invite",
    "revoke_role",
    "suspend_tenant",
    "delete_tenant",
    "set_tenant_operator_settings",
    "run_telemetry_deletions",
    "verify_domain",
    "set_domain_policy",
    "remove_domain",
    "deny_join_request",
    "set_tenant_secret",
    "delete_tenant_secret",
    "generate_deploy_key",
    "set_git_source",
    "sync_config_now",
    "bind_github_app",
    "unbind_github_app",
    "switch_tenant",  # the connection moves to another tenant (TEMPA-093): the current token stops
    "disconnect_mcp_connection",
    "disconnect_tenant_mcp_connection",  # any member's, for platform owners
    "disconnect_mcp_sign_in",  # TEMPA-283: your own sign-in to a per-user MCP server
    "revoke_my_device",  # one of your own devices (TEMPA-277)
    "withdraw_exception_request",  # TEMPA-278: closes your own request
    "decline_exception_request",  # TEMPA-278: closes the request with a reason
    "publish_draft",
    "discard_draft",
    # Switching the source of truth (TEMPA-090): live and the Git sync change.
    "import_config",
    "switch_config_mode",
    # Staged rollouts and kill switches (TEMPA-091): what developers get changes at their next sync.
    "promote_rollout",
    "abort_rollout",
    "engage_kill_switch",
    "release_kill_switch",
    "withdraw_draft_approval",  # takes an approval away (TEMPA-088)
    "yank_library_version",
    "unsubscribe_pack",
    "run_usage_metering",  # replaces the stored days with recomputed ones (TEMPA-072)
    # Plan changes (TEMPA-074): what the tenant pays changes.
    # Assigning a plan (TEMPA-209): the tenant's limits change, not what it is billed.
    # A partner's client's branding (#676): how the client's Tempa looks to its people.
    # Audit forwarding (TEMPA-133): where the tenant's audit log goes.
    "set_audit_forwarding",
    "remove_audit_forwarding",
    "set_git_connection",
    "remove_git_connection",
}
OPERATOR_TOOLS = {
    "list_all_tenants",
    "get_tenant",
    "suspend_tenant",
    "reactivate_tenant",
    "export_tenant",
    "import_tenant",
    "delete_tenant",
    "set_tenant_operator_settings",
    "tenant_support_view",
    "tenant_effective_profile",
    "list_telemetry_deletions",
    "run_telemetry_deletions",
    "installation_health",
    "list_mcp_clients",
    "yank_library_version",
    "list_usage",
    "run_usage_metering",
    "operator_search",
    "list_incidents",
    "create_incident",
    "post_incident_update",
    "draft_incident_notification",
}
"""The installation's operators only (TEMPA-057): every other caller gets 403 from the REST call behind it.
The cloud module's operator tools: modules/cloud/tests/test_cloud_mcp_tools.py."""


def rpc(client: TestClient, token: str | None, method: str, params: dict[str, Any] | None = None) -> Any:
    headers = HEADERS | (auth(token) if token else {})
    init = {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    assert client.post("/mcp", json=init, headers=headers).status_code == 200
    response = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def call(client: TestClient, token: str | None, tool_name: str, **arguments: Any) -> tuple[bool, Any]:
    result = rpc(client, token, "tools/call", {"name": tool_name, "arguments": arguments})["result"]
    text = result["content"][0]["text"] if result.get("content") else ""
    if result.get("isError"):
        return False, text
    return True, result.get("structuredContent", {}).get("result", json.loads(text) if text else None)


def test_discovery_lists_the_mcp_url(client: TestClient) -> None:
    assert client.get("/.well-known/tempa.json").json()["mcp_url"] == "https://tempa.test/mcp"


def test_tools_and_annotations(
    no_installed_modules: None, client: TestClient, published: ConfigVersion
) -> None:
    """The core's own tools, without any module; each module tests its own (the evidence module's: TEMPA-324,
    the cloud module's: TEMPA-325)."""
    tools = {t["name"]: t for t in rpc(client, OWNER, "tools/list")["result"]["tools"]}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS | ACTION_TOOLS
    for name in READ_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is True
    for name in WRITE_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is False
        assert tools[name]["annotations"]["destructiveHint"] is False
    for name in ACTION_TOOLS:
        assert tools[name]["annotations"]["destructiveHint"] is True


CLOUD_TOOLS = {
    *("get_tenant_plan", "set_tenant_plan", "list_plans", "get_tenant_billing", "run_seat_report"),
    *("get_billing", "list_invoices", "start_checkout", "open_billing_portal", "sync_billing", "change_plan"),
    *("withdraw_plan_change", "cancel_subscription", "resume_subscription", "get_tenant_partner"),
    *("list_partner_clients", "get_partner_billing", "set_client_billing", "get_client_plan"),
    *("set_client_plan", "preview_client_branding", "set_client_branding", "remove_client_branding"),
    *("get_partner_client", "create_partner_client", "suspend_partner_client", "reactivate_partner_client"),
    *("export_partner_client",),
    *("grant_partner_access", "revoke_partner_access", "list_partner_people", "revoke_partner_person"),
    *("request_partner_client_directory", "list_partner_packs", "publish_partner_pack", "yank_partner_pack"),
    *("set_partner_pack_visibility", "set_default_client_packs", "list_client_pack_status"),
    *("propose_partner_pack", "get_partner_overview", "create_tenant", "set_tenant_partner"),
    *("list_directory_requests", "approve_directory_request", "deny_directory_request", "list_tenant_costs"),
    *("get_funnel", "get_funnel_stuck", "list_installations", "revoke_installation"),
}
"""The cloud module's tools (TEMPA-325), by name: the console's pages and its registry of calls (tempa-web's
API_CALLS) still name their routes, so the UI/MCP parity below counts them. Their own tests:
modules/cloud/tests/test_cloud_mcp_tools.py."""


def test_the_installed_modules_add_their_tools(client: TestClient, published: ConfigVersion) -> None:
    """With the installed modules (the cloud module, and the evidence module next to it), every core tool is
    still there, and the cloud module's."""
    if "cloud" not in {m.id for m in loader.discover()}:
        pytest.skip("the cloud module is not installed (the public core)")
    tools = {t["name"] for t in rpc(client, OWNER, "tools/list")["result"]["tools"]}
    assert tools >= READ_TOOLS | WRITE_TOOLS | ACTION_TOOLS | CLOUD_TOOLS


def test_tools_need_a_token(client: TestClient, published: ConfigVersion) -> None:
    """Without a token the request never reaches a tool: 401 with the challenge that leads an MCP client to
    Tempa's OAuth (TEMPA-092, tests/test_mcp_oauth.py)."""
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "tools/list"}, headers=HEADERS)
    assert response.status_code == 401
    assert (
        'resource_metadata="https://tempa.test/.well-known/oauth-protected-resource/mcp"'
        in (response.headers["www-authenticate"])
    )


def test_a_tool_argument_stays_one_path_segment(client: TestClient, published: ConfigVersion) -> None:
    """TEMPA-235: `node="team-platform/members"` reached GET /v1/nodes/team-platform/members."""
    for tool, arguments in [
        ("get_node", {"node": "team-platform/members"}),
        ("get_effective_profile", {"node": "team-platform/../team-data"}),
    ]:
        ok, text = call(client, OWNER, tool, **arguments)
        assert not ok and "400" in text and "not a valid identifier" in text, (tool, text)


def test_same_scope_as_the_ui(client: TestClient, published: ConfigVersion) -> None:
    ok, tree = call(client, LEAD, "list_nodes")
    assert ok and [n["id"] for n in tree["nodes"]] == ["team-platform"]
    ok, text = call(client, LEAD, "get_node", node="team-data")
    assert not ok and "403: outside your part of the tree" in text
    ok, repos = call(client, LEAD, "list_repos")
    assert ok and {r["repo"] for r in repos["repos"]} == {
        "github.com/devleaps/shop",
        "github.com/devleaps/billing-api",
    }


def test_effective_profile_and_explain(client: TestClient, published: ConfigVersion) -> None:
    ok, body = call(client, LEAD, "get_effective_profile", node="team-platform")
    assert ok and [b["name"] for b in body["profile"]["policies"]["bundles"]] == ["universal", "python_uv"]
    universal = next(i for i in body["coverage"]["items"] if i["name"] == "universal")
    assert universal["harnesses"]["codex"]["rule"] == "ask-as-deny"
    ok, explained = call(
        client,
        LEAD,
        "explain_decision",
        node="team-platform",
        tool="Bash",
        input={"command": "pip install x"},
    )
    assert ok
    assert explained["decision"]["decision"] == "deny"
    assert explained["decision"]["policy_ids"] == ["python_uv"]
    assert [b["name"] for b in explained["bundles"]] == ["universal", "python_uv"]


def test_explain_endpoint_scope(client: TestClient, published: ConfigVersion) -> None:
    body = {"tool": "Bash", "input": {"command": "git status"}}
    assert (
        client.post("/v1/nodes/team-platform/explain", json=body, headers=auth(LEAD)).json()["decision"][
            "decision"
        ]
        == "allow"
    )
    assert client.post("/v1/nodes/team-data/explain", json=body, headers=auth(LEAD)).status_code == 403


def test_actions_are_audited_with_channel_mcp(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    me = client.get("/v1/me", headers=auth(entra_token("dev@example.com", ["grp-platform"]))).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    device = Device(user_id=user.id)
    db.add(device)
    db.commit()
    ok, revoked = call(client, NL_ADMIN, "revoke_device", device_id=str(device.id))
    assert ok and revoked["revoked_at"]
    ok, _ = call(client, OWNER, "rollback_config", sha="fixture1")
    assert ok
    rows = {r.action: r.channel for r in db.scalars(select(AuditLog))}
    assert rows["device.revoke"] == "mcp"
    assert rows["config.rollback"] == "mcp"


def test_spoofed_channel_header_is_ignored(client: TestClient, published: ConfigVersion, db: Session) -> None:
    client.post(
        "/v1/kill-list",
        json={"kind": "skill", "name": "x", "reason": "r"},
        headers=auth(OWNER) | {"X-Tempa-Channel": "mcp"},
    )
    row = db.scalar(select(AuditLog).where(AuditLog.action == "kill_list.add"))
    assert row is not None and row.channel == "api"


def test_read_tools_reach_their_endpoints(client: TestClient, published: ConfigVersion) -> None:
    assert call(client, OWNER, "list_config_versions")[1]["versions"][0]["sha"] == "fixture1"
    assert call(client, OWNER, "list_devices")[0]
    assert call(client, OWNER, "get_audit", limit=5)[0]
    assert call(client, OWNER, "get_kpi", kpi="enrolment")[1]["kpi"] == "enrolment"


def test_get_overview_scopes_to_a_node_like_the_hub(client: TestClient, published: ConfigVersion) -> None:
    ok, body = call(client, LEAD, "get_overview", node="team-platform")
    assert ok and body["node"] == "team-platform"
    assert body["team"]["scopes"] == ["devleaps.opco-nl.dept-delivery.team-platform"]
    ok, text = call(client, LEAD, "get_overview", node="team-data")
    assert not ok and "403" in text


class KpiClickHouse:
    """Records the KPI queries; answers one Copilot row whatever the SQL."""

    def __init__(self) -> None:
        self.params: list[dict[str, str]] = []

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        self.params.append(params)
        return [
            {
                "team": "team-platform",
                "harness": "copilot",
                "week": "2026-10-12",
                "active_developers": "1",
                "sessions": "2",
                "prompts": "3",
                "tokens": "370",
                "cost_usd": "0",
                "policy_denials": "1",
                "decisions_allow": "4",
                "decisions_ask": "0",
                "decisions_deny": "1",
                "agent_turns": "1",
                "nano_aiu": "2500000000",
                "policy_id": "universal",
                "decision": "deny",
                "decisions": "1",
            }
        ]


def test_get_kpi_filters_on_a_harness_like_the_rest_call(
    app: FastAPI, client: TestClient, published: ConfigVersion
) -> None:
    """TEMPA-127: the dashboard's harness filter is a get_kpi argument, with the same answer and refusals."""
    fake = KpiClickHouse()
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: fake)
    period = {"from": "2026-10-01T00:00:00Z", "to": "2026-10-29T00:00:00Z"}
    for name in ("harness_use", "active_use", "policy_decisions"):
        rest = client.get(
            f"/v1/kpis/{name}", params={"harness": "copilot"} | period, headers=auth(OWNER)
        ).json()
        ok, tool = call(
            client, OWNER, "get_kpi", kpi=name, harness="copilot", start=period["from"], end=period["to"]
        )
        assert ok and tool == rest and tool["harness"] == "copilot"
    # The tool asks what the REST call just asked: answered from the dashboards' cache (kpis.RESULT_CACHE).
    assert [p["harness"] for p in fake.params] == ["copilot"] * 3
    ok, text = call(client, OWNER, "get_kpi", kpi="enrolment", harness="copilot")
    assert not ok and "422: the harness filter applies to the telemetry KPIs only" in text
    ok, text = call(client, OWNER, "get_kpi", kpi="active_use", harness="emacs")
    assert not ok and "422" in text
    ok, text = call(client, LEAD, "get_kpi", kpi="harness_use", harness="copilot", node="team-data")
    assert not ok and "403: outside your part of the tree" in text


class ItemsClickHouse:
    """Answers 25 work items in develop, nothing live and no session totals."""

    def query(self, sql: str, params: dict[str, str]) -> list[dict[str, Any]]:
        if not sql.startswith("-- query: items"):
            return []
        return [
            {
                "key": f"org/repo#{i}",
                "item_url": "",
                "item_title": "",
                "item_tracker": "github",
                "item_team": "team-platform",
                "first_at": "2026-10-17 09:00:00",
                "last_at": f"2026-10-18 09:{59 - i:02d}:00",
                "latest_step": "develop",
                "latest_sub_step": "",
                "step_at": "2026-10-18 09:00:00",
                "delivered_at": "1970-01-01 00:00:00",
                "session_ids": [f"s{i}"],
                "people": [],
            }
            for i in range(25)
        ]


def test_work_items_pages_a_column_like_the_rest_call(
    app: FastAPI, client: TestClient, published: ConfigVersion
) -> None:
    """#675: the tool takes the board's paging (limit, offset per column) and answers the totals."""
    app.dependency_overrides[get_telemetry_store] = lambda: ClickHouseStore(lambda _: ItemsClickHouse())
    query: dict[str, Any] = {"limit": 20, "offset": ["develop:20"]}
    rest = client.get("/v1/work/items", params=query, headers=auth(OWNER)).json()
    ok, tool = call(client, OWNER, "work_items", **query)
    assert ok and tool["totals"] == rest["totals"] == {"develop": 25}
    assert [r["item"]["key"] for r in tool["rows"]] == [r["item"]["key"] for r in rest["rows"]]
    assert len(tool["rows"]) == 5
    ok, tool = call(client, OWNER, "work_items", group="all", column_limit=["all:3"])
    assert ok and len(tool["rows"]) == 3 and tool["totals"] == {"all": 25}
    ok, text = call(client, OWNER, "work_items", offset=["develop"])
    assert not ok and "422" in text


WEB_CLIENT = Path(__file__).parents[2] / "web" / "src" / "lib" / "api.ts"
# Every call tempa-web makes (method and path), mapped to the MCP tool that does the same (tech spec 10.1).
PARITY = {
    "GET /v1/nodes": "list_nodes",
    "GET /v1/nodes/{id}": "get_node",
    "GET /v1/nodes/{id}/effective": "get_effective_profile",
    "POST /v1/nodes/{id}/explain": "explain_decision",
    "GET /v1/nodes/{id}/view-as": "list_view_as",
    "GET /v1/kpis/{kpi}": "get_kpi",
    "GET /v1/work/now": "work_now",
    "GET /v1/work/delivered": "work_delivered",
    "GET /v1/work/item": "work_item_log",
    "GET /v1/work/items": "work_items",
    "GET /v1/devices": "list_devices",
    "GET /v1/overview": "get_overview",
    "GET /v1/audit": "get_audit",
    "GET /v1/tenant/audit/export": "export_audit_log",  # the download streams through /api/audit/export
    "GET /v1/audit/actors": "list_audit_actors",
    "GET /v1/audit/verify": "verify_audit_range",
    "GET /v1/audit/export": "export_audit_entries",  # the download streams through /api/audit/entries
    "GET /v1/tenant/privacy": "get_privacy",  # the Privacy page (TEMPA-292)
    # The decision trails (#678); the JSON download streams through /api/evidence/decision-trail.
    "GET /v1/decision-trails": "list_decision_trails",
    "GET /v1/decision-trails/{id}": "get_decision_trail",
    "GET /v1/decision-trails/{id}/content": "get_decision_trail",
    "GET /v1/decision-trails/{id}/timeline": "get_trail_timeline",
    "GET /v1/decision-trails/{id}/timeline/{entry}": "get_trail_timeline",
    "GET /v1/decision-trails/{id}/timeline/export": "export_trail_timeline",
    "GET /v1/session-trails/{id}/timeline": "get_trail_timeline",
    "GET /v1/session-trails/{id}/timeline/{entry}": "get_trail_timeline",
    # The trails of whole sessions; the JSONL download streams through /api/evidence/session-trail.
    "GET /v1/decision-trails/by-commit/{sha}": "find_commit_trail",
    "GET /v1/session-trails": "list_session_trails",
    "GET /v1/session-trails/{id}": "get_session_trail",
    "GET /v1/session-trails/{id}/content": "get_session_trail",
    # The decision trail check. Declaring commits has no tool: an agent must not declare its own work.
    "GET /v1/trail-checks": "list_trail_checks",
    "GET /v1/trail-checks/{id}": "get_trail_check",
    "GET /v1/trail-checks/connections": "list_git_connections",
    "PUT /v1/trail-checks/connections": "set_git_connection",
    "DELETE /v1/trail-checks/connections/{id}": "remove_git_connection",
    # Settings, Audit forwarding (TEMPA-133); the secret goes through PUT /v1/tenant/secrets/{name}.
    "GET /v1/tenant/audit/forwarding": "get_audit_forwarding",
    "PUT /v1/tenant/audit/forwarding": "set_audit_forwarding",
    "DELETE /v1/tenant/audit/forwarding": "remove_audit_forwarding",
    "GET /v1/config/versions": "list_config_versions",
    "GET /v1/config/versions/{id}": "get_config_version",
    "GET /v1/config/versions/{id}/files": "get_config_version",
    "GET /v1/config/versions/{id}/files/{path}": "read_config_version_file",
    "GET /v1/config/versions/{id}/diff": "diff_config_versions",
    "GET /v1/kill-list": "list_kill_list",
    "GET /v1/guardrails": "get_guardrails",  # the Guardrails page (gap audit 5.4 step 7)
    "GET /v1/guardrails/asks": "get_asks_report",
    "POST /v1/guardrails/asks/draft": "draft_from_ask",
    "GET /v1/tenant/settings": "get_tenant_settings",
    "PATCH /v1/tenant/settings": "update_tenant_settings",
    "GET /v1/tenant/onboarding": "get_onboarding",
    "PATCH /v1/tenant/onboarding": "dismiss_onboarding",
    "POST /v1/config/rollback": "rollback_config",
    # The config source's syncs and webhook (TEMPA-081). Generating the webhook secret is the one call whose
    # MCP tool refuses (generate_deploy_key with webhook_secret): its value must not reach a model's context.
    "GET /v1/config/source": "get_config_source",
    "GET /v1/config/source/syncs": "list_config_syncs",
    "POST /v1/config/sync": "sync_config_now",
    "POST /v1/config/source/test": "test_config_source",
    # The GitHub App (TEMPA-080).
    "GET /v1/config/github-app": "get_github_app",
    "POST /v1/config/github-app/install": "start_github_app_install",
    "POST /v1/config/github-app/bind": "bind_github_app",
    "DELETE /v1/config/github-app": "unbind_github_app",
    # Config drafts (TEMPA-084).
    "GET /v1/config/drafts": "list_drafts",
    "POST /v1/config/drafts": "create_draft",
    "GET /v1/config/drafts/{id}": "get_draft",
    "GET /v1/config/drafts/{id}/file": "get_draft_file",
    "PUT /v1/config/drafts/{id}/file": "put_draft_file",
    "DELETE /v1/config/drafts/{id}/file": "delete_draft_file",
    "POST /v1/config/drafts/{id}/rename": "rename_draft_file",
    "GET /v1/config/drafts/{id}/diff": "diff_draft",
    "POST /v1/config/drafts/{id}/preview": "preview_draft",
    "POST /v1/config/drafts/{id}/rebase": "rebase_draft",
    "POST /v1/config/drafts/{id}/publish": "publish_draft",
    "POST /v1/config/drafts/{id}/discard": "discard_draft",
    # Switching the source of truth (TEMPA-090); the zip download goes through tempa-web's own route.
    "GET /v1/config/export": "get_config_export",
    "POST /v1/config/export/push": "export_config",
    "POST /v1/config/import": "import_config",
    "POST /v1/config/mode": "switch_config_mode",
    # Git tenants: a draft becomes a pull request (TEMPA-089).
    "POST /v1/config/drafts/{id}/pull-request": "open_draft_pull_request",
    # Staged rollouts and kill switches (TEMPA-091); staging is publish_draft with canary nodes.
    "GET /v1/config/rollout": "get_rollout",
    "POST /v1/config/rollout/promote": "promote_rollout",
    "POST /v1/config/rollout/abort": "abort_rollout",
    "POST /v1/config/kill-switches": "engage_kill_switch",
    "POST /v1/config/kill-switches/release": "release_kill_switch",
    # Approvals for managed tenants (TEMPA-088).
    "POST /v1/config/drafts/{id}/approve": "approve_draft",
    "POST /v1/config/drafts/{id}/approvals/withdraw": "withdraw_draft_approval",
    "POST /v1/config/uploads": "upload_config",
    # The tree editor (TEMPA-085): one endpoint, one tool per operation (draft_update_node,
    # draft_move_node, draft_delete_node and draft_set_setting call it too).
    "GET /v1/config/drafts/{id}/tree": "get_draft_tree",
    "POST /v1/config/drafts/{id}/tree": "draft_add_node",
    "GET /v1/config/settings-catalogue": "get_settings_catalogue",
    # The asset editors (TEMPA-086): one endpoint for the operations (draft_rename_asset and
    # draft_delete_asset call it too).
    "GET /v1/config/drafts/{id}/assets": "draft_list_assets",
    "GET /v1/config/drafts/{id}/assets/{kind}/{name}": "draft_get_asset",
    "POST /v1/config/drafts/{id}/assets": "draft_put_asset",
    # The policy editor (TEMPA-087): one endpoint for the operations (draft_rename_policy_bundle and
    # draft_delete_policy_bundle call it too), and the test runner (the explain panel is a traced test run).
    "GET /v1/config/drafts/{id}/policies": "draft_list_policy_bundles",
    "GET /v1/config/drafts/{id}/policies/{bundle}/files/{file}": "draft_get_policy_file",
    "POST /v1/config/drafts/{id}/policies": "draft_put_policy_file",
    "POST /v1/config/drafts/{id}/policies/test": "draft_test_policies",
    "POST /v1/devices/{id}/revoke": "revoke_device",
    "GET /v1/nodes/{id}/members": "list_members",
    "POST /v1/nodes/{id}/members": "grant_role",
    "DELETE /v1/nodes/{id}/members/{user}/roles/{role}": "revoke_role",
    "POST /v1/nodes/{id}/invitations": "invite_member",
    "POST /v1/invitations/{id}/revoke": "revoke_invite",
    "GET /v1/me/tenants": "list_tenants",
    # Connected apps and the registered clients (TEMPA-099).
    "GET /v1/me/mcp-connections": "list_mcp_connections",
    "POST /v1/me/mcp-connections/{id}/revoke": "disconnect_mcp_connection",
    "GET /v1/tenant/mcp-connections": "list_tenant_mcp_connections",
    "POST /v1/tenant/mcp-connections/{id}/revoke": "disconnect_tenant_mcp_connection",
    # Signing in to MCP servers yourself (TEMPA-283); connecting starts in the browser (NOT_CAPABILITIES).
    "GET /v1/me/connections": "list_my_mcp_sign_ins",
    "DELETE /v1/me/connections/{endpoint}": "disconnect_mcp_sign_in",
    "GET /v1/tenant/connections": "list_tenant_mcp_sign_ins",
    # The Context page (gap audit step 8): the live MCP endpoints and which nodes get them.
    "GET /v1/context": "get_context",
    "GET /v1/me/devices": "list_my_devices",
    "POST /v1/me/devices/{id}/revoke": "revoke_my_device",
    # My decisions and exception requests (TEMPA-278).
    "GET /v1/me/decisions": "list_my_decisions",
    # My profile (TEMPA-258): the person's own effective profile and explain.
    "GET /v1/me/profile": "get_my_profile",
    "POST /v1/me/explain": "explain_my_decision",
    "GET /v1/me/exception-requests": "list_my_exception_requests",
    "POST /v1/exception-requests": "request_exception",
    "POST /v1/exception-requests/{id}/withdraw": "withdraw_exception_request",
    "GET /v1/exception-requests": "list_exception_requests",
    "POST /v1/exception-requests/{id}/draft": "draft_from_exception_request",
    "POST /v1/exception-requests/{id}/decline": "decline_exception_request",
    "GET /v1/me/notifications": "get_my_notifications",
    "PUT /v1/me/notifications": "set_my_notifications",
    "GET /v1/operator/mcp-clients": "list_mcp_clients",
    # Verified domains and join requests (TEMPA-065).
    "GET /v1/tenant/domains": "list_domains",
    "POST /v1/tenant/domains": "add_domain",
    "POST /v1/tenant/domains/{domain}/verify": "verify_domain",
    "PATCH /v1/tenant/domains/{domain}": "set_domain_policy",
    "DELETE /v1/tenant/domains/{domain}": "remove_domain",
    "GET /v1/join-requests": "list_join_requests",
    "POST /v1/join-requests/{id}/approve": "approve_join_request",
    "POST /v1/join-requests/{id}/deny": "deny_join_request",
    # The tenant's encrypted secrets (TEMPA-053).
    "GET /v1/tenant/secrets": "list_tenant_secrets",
    "PUT /v1/tenant/secrets/{name}": "set_tenant_secret",
    "DELETE /v1/tenant/secrets/{name}": "delete_tenant_secret",
    "POST /v1/tenant/secrets/{name}/generate": "generate_deploy_key",
    # The operator console (TEMPA-057).
    "GET /v1/operator/tenants": "list_all_tenants",
    "POST /v1/operator/tenants": "create_tenant",
    "GET /v1/operator/tenants/{id}": "get_tenant",
    "POST /v1/operator/tenants/{id}/suspend": "suspend_tenant",
    "POST /v1/operator/tenants/{id}/reactivate": "reactivate_tenant",
    "POST /v1/operator/tenants/{id}/export": "export_tenant",
    "DELETE /v1/operator/tenants/{id}": "delete_tenant",
    "PATCH /v1/operator/tenants/{id}/settings": "set_tenant_operator_settings",
    "GET /v1/operator/tenants/{id}/support": "tenant_support_view",
    "GET /v1/operator/tenants/{id}/support/nodes/{node}/effective": "tenant_effective_profile",
    "GET /v1/operator/telemetry-deletions": "list_telemetry_deletions",
    "POST /v1/operator/telemetry-deletions/run": "run_telemetry_deletions",
    "GET /v1/operator/health": "installation_health",
    # The fleet of reporting installations (TEMPA-346, the cloud module).
    "GET /v1/operator/installations": "list_installations",
    "POST /v1/operator/installations/{id}/revoke": "revoke_installation",
    # Usage metering (TEMPA-072).
    "GET /v1/operator/usage": "list_usage",
    # Cost per tenant (TEMPA-076).
    "GET /v1/operator/costs": "list_tenant_costs",
    # Plans (TEMPA-071, tools TEMPA-096); tempa-web reads the plan through the tenant settings today.
    "GET /v1/tenant/plan": "get_tenant_plan",
    "GET /v1/plans": "list_plans",
    # Billing through Stripe (TEMPA-073).
    "GET /v1/tenant/billing": "get_billing",
    "POST /v1/tenant/billing/sync": "sync_billing",
    "POST /v1/tenant/billing/checkout": "start_checkout",
    "POST /v1/tenant/billing/portal": "open_billing_portal",
    "GET /v1/tenant/billing/invoices": "list_invoices",
    # Plan changes (TEMPA-074).
    "POST /v1/tenant/billing/change": "change_plan",
    "DELETE /v1/tenant/billing/change": "withdraw_plan_change",
    "POST /v1/tenant/billing/cancel": "cancel_subscription",
    "POST /v1/tenant/billing/resume": "resume_subscription",
    # The self-serve funnel (TEMPA-108).
    "GET /v1/operator/funnel": "get_funnel",
    "GET /v1/operator/funnel/stuck": "get_funnel_stuck",
    "GET /v1/operator/search": "operator_search",
    # Partner billing (TEMPA-170).
    "GET /v1/partner/billing": "get_partner_billing",
    "PUT /v1/partner/clients/{id}/billing": "set_client_billing",
    # Assigning a plan (TEMPA-209); get_tenant_plan with a tenant is the operators' read.
    "GET /v1/operator/tenants/{id}/plan": "get_tenant_plan",
    "PUT /v1/operator/tenants/{id}/plan": "set_tenant_plan",
    "GET /v1/partner/clients/{id}/plan": "get_client_plan",
    "PUT /v1/partner/clients/{id}/plan": "set_client_plan",
    # A partner's client's branding (#676).
    "PUT /v1/partner/clients/{id}/branding": "set_client_branding",
    "DELETE /v1/partner/clients/{id}/branding": "remove_client_branding",
    "POST /v1/partner/clients/{id}/branding/preview": "preview_client_branding",
    "GET /v1/tenant/branding": "get_tenant_branding",
    # The status page and incidents (TEMPA-131).
    "GET /v1/status": "get_status",
    "GET /v1/operator/incidents": "list_incidents",
    "POST /v1/operator/incidents": "create_incident",
    "POST /v1/operator/incidents/{id}/updates": "post_incident_update",
    "POST /v1/operator/incidents/{id}/notification-draft": "draft_incident_notification",
    # Partner tenants (TEMPA-168).
    "GET /v1/tenant/partner": "get_tenant_partner",
    "PATCH /v1/operator/tenants/{id}/partner": "set_tenant_partner",
    "GET /v1/operator/directory-requests": "list_directory_requests",
    "POST /v1/operator/directory-requests/{id}/approve": "approve_directory_request",
    "POST /v1/operator/directory-requests/{id}/deny": "deny_directory_request",
    "GET /v1/partner/clients": "list_partner_clients",
    "POST /v1/partner/clients": "create_partner_client",
    "GET /v1/partner/clients/{id}": "get_partner_client",
    "POST /v1/partner/clients/{id}/suspend": "suspend_partner_client",
    "POST /v1/partner/clients/{id}/reactivate": "reactivate_partner_client",
    "POST /v1/partner/clients/{id}/export": "export_partner_client",
    "POST /v1/partner/clients/{id}/access": "grant_partner_access",
    "DELETE /v1/partner/clients/{id}/access/{user}/roles/{role}": "revoke_partner_access",
    "POST /v1/partner/clients/{id}/directories": "request_partner_client_directory",
    # Partner content (TEMPA-169).
    "GET /v1/partner/library/packs": "list_partner_packs",
    "GET /v1/partner/library/clients": "list_client_pack_status",
    "PUT /v1/partner/library/settings": "set_default_client_packs",
    "POST /v1/partner/library/packs/{id}/proposals": "propose_partner_pack",
    "GET /v1/partner/overview": "get_partner_overview",
    # A partner's people across its clients (TEMPA-291).
    "GET /v1/partner/people": "list_partner_people",
    "POST /v1/partner/people/{id}/revoke": "revoke_partner_person",
    # The starter library (TEMPA-117); tempa-web browses it with TEMPA-121.
    "GET /v1/library/packs": "list_library_packs",
    "GET /v1/library/packs/{id}": "get_library_pack",
    "GET /v1/library/packs/{id}/versions/{version}": "get_library_pack",
    "GET /v1/library/packs/{id}/versions/{version}/files": "get_library_pack",
    "GET /v1/library/packs/{id}/versions/{version}/files/{path}": "read_library_file",
    # The library in tempa-web (TEMPA-121).
    "GET /v1/library/packs/{id}/versions/{version}/assets": "get_library_pack",
    "GET /v1/library/packs/{id}/versions/{version}/file": "read_library_file",
    "POST /v1/library/subscriptions/preview": "preview_subscription",
    "POST /v1/operator/library/packs/{id}/versions/{version}/yank": "yank_library_version",
    # Library pack subscriptions (TEMPA-118).
    "GET /v1/library/subscriptions": "list_subscriptions",
    "POST /v1/library/subscriptions": "subscribe_pack",
    "PATCH /v1/library/subscriptions/{id}": "set_pack_proposals",
    "DELETE /v1/library/subscriptions/{id}": "unsubscribe_pack",
    "POST /v1/library/subscriptions/proposals": "propose_pack_updates",
    "GET /v1/config/drafts/{id}/archive": "get_draft_archive",
}
# Calls that are about the web session itself, not a capability. Accepting an invite is part of signing in:
# the person accepting it has no role yet, so there is nothing for an MCP client to do on their behalf. The
# Google and GitHub sign-in calls (TEMPA-062) are the login itself, made before anyone is signed in.
NOT_CAPABILITIES = {
    "GET /v1/me",
    "POST /v1/auth/login",
    "GET /v1/kpis",
    "POST /v1/invitations/accept",
    # The invite page's preview before Accept (TEMPA-222): the token holder's, before anyone is signed in.
    "POST /v1/invitations/preview",
    "GET /v1/auth/providers",
    "POST /v1/auth/token",
    # tempa-web's server ending a Tempa sign-in when the person signs out (TEMPA-229).
    "POST /v1/auth/logout",
    # Whether self-serve signup is open (TEMPA-105): the public signup page, before anyone is signed in.
    "GET /v1/signup",
    # Declaring commits without a decision trail: a person's own statement, which an agent must not make.
    "POST /v1/trail-checks/{id}/declarations",
    # tempa-web's server counting a public page view (TEMPA-108): not something a person does.
    "POST /v1/funnel/visits",
    # A visitor's contact or demo request on the public site (TEMPA-109): before anyone is signed in.
    "GET /v1/contact",
    "POST /v1/contact",
    # The person's own logins (TEMPA-212): adding or removing a way to sign in is a browser action, never an
    # AI client's; the routes refuse device and config tokens too.
    "GET /v1/me/logins",
    "DELETE /v1/me/logins/{id}",
    "POST /v1/me/logins/start",
    # Connecting to a per-user MCP server (TEMPA-283) is the person's own sign-in there, in their browser
    # (bound to it by a cookie); the route refuses device tokens.
    "POST /v1/me/connections/{endpoint}/start",
    # A tenant's branding and its images (#676) for the sign-in, invite and choose-tenant pages, before anyone
    # is signed in; get_tenant_branding reads one's own.
    "GET /v1/branding/{id}",
    "GET /v1/branding/{id}/assets/{asset}",
    # An installation's status report token (TEMPA-346) is shown once to the operator in the browser: its
    # value must not reach a model's context, so adding an installation and issuing a token have no MCP tool.
    "POST /v1/operator/installations",
    "POST /v1/operator/installations/{id}/token",
}


@pytest.mark.skipif(
    not WEB_CLIENT.exists(), reason="tempa-web's typed client registry is not on this branch yet"
)
def test_every_ui_call_has_an_mcp_tool() -> None:
    source = WEB_CLIENT.read_text()
    calls = {f"{m} {p}" for m, p in re.findall(r'method:\s*"(\w+)",\s*path:\s*"(/v1/[^"]*)"', source)}
    # Every API path in the client is a registered call (none bypasses API_CALLS).
    paths = {re.sub(r"\$\{[^}]+\}", "{id}", p) for p in re.findall(r"[\"'`](/v1/[^\"'`?]*)", source)}
    assert paths == {c.split(" ", 1)[1] for c in calls}
    missing = sorted(c for c in calls - NOT_CAPABILITIES if c not in PARITY)
    assert not missing, f"UI calls without an MCP tool: {missing}"
    assert set(PARITY.values()) <= READ_TOOLS | WRITE_TOOLS | ACTION_TOOLS | CLOUD_TOOLS
