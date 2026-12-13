"""The Context page (gap audit 5.4, step 8): the tenant's MCP endpoints in the live config and which endpoints
and tools each node's developers get, for anyone with config.read, scoped to their part of the tree."""

from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion
from tempa_api.profile import KilledAsset, UserContext, resolve
from tempa_api.services import context as context_service
from tempa_api.services.context import endpoints_json, node_json, pack_of
from tempa_config import load_and_validate
from tempa_config.model import ConfigModel
from tests.auth_helpers import auth
from tests.conftest import CONFIG_FIXTURE
from tests.test_mcp_server import call
from tests.test_privacy import AUDITOR, DEV, LEAD, NL_ADMIN, OWNER

ALL_NODES = ["devleaps", "opco-nl", "dept-delivery", "team-platform", "team-data", "opco-sr"]
SECOND_BRAIN = {
    "name": "company-docs",
    "auth": "tempa-device",
    "tools": ["search", "fetch"],
    "from": "devleaps",
}


def fixture_model() -> ConfigModel:
    model, issues = load_and_validate(CONFIG_FIXTURE)
    assert model is not None, issues
    return model


def context(client: TestClient, token: str = OWNER) -> Any:
    return client.get("/v1/context", headers=auth(token))


# --- pure: no database --------------------------------------------------------------------------------------


def test_an_endpoint_says_where_it_comes_from_and_how_it_is_reached() -> None:
    [endpoint] = endpoints_json(fixture_model(), {}, frozenset())
    assert endpoint == {
        "name": "company-docs",
        "description": "The company's documents through an MCP gateway",
        "url": "https://mcp.orq.ai/v1/devleaps/company-docs",
        "auth": "tempa-device",
        "scope": None,
        "tools": ["search", "fetch"],
        "source": "mcp/company-docs.yaml",
        "pack": None,
        "withdrawn": False,
    }


def test_the_tenants_url_wins_and_the_kill_list_withdraws() -> None:
    urls = {"company-docs": "https://atlas.example.com/mcp"}
    [endpoint] = endpoints_json(fixture_model(), urls, frozenset({KilledAsset("mcp", "company-docs")}))
    assert endpoint["url"] == "https://atlas.example.com/mcp" and endpoint["withdrawn"] is True


def test_an_endpoint_from_a_pack_names_the_pack() -> None:
    assert pack_of("packs/atlas-pack/mcp/atlas.yaml") == "atlas-pack"
    assert pack_of("mcp/company-docs.yaml") is None
    assert pack_of("packs") is None


def test_a_node_lists_the_endpoints_its_profile_carries_with_the_level_that_set_them() -> None:
    model = fixture_model()
    profile = resolve(
        model, version="v1", user=UserContext(), repo=None, now=datetime.now(UTC), node_id="team-data"
    ).profile
    body = node_json(model.nodes["team-data"], "live", profile)
    assert body == {
        "node": "team-data",
        "name": "Data",
        "kind": "team",
        "path": "devleaps.opco-nl.team-data",
        "repos": ["github.com/Devleaps/analytics"],
        "via": "live",
        "endpoints": [SECOND_BRAIN],
    }


# --- the route, against Postgres ----------------------------------------------------------------------------


def test_a_platform_owner_sees_every_endpoint_and_every_node(
    client: TestClient, published: ConfigVersion
) -> None:
    response = context(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == "fixture1" and body["strict_repos"] is False
    assert [e["name"] for e in body["endpoints"]] == ["company-docs"]
    assert [n["node"] for n in body["nodes"]] == ALL_NODES
    assert all(n["endpoints"] == [SECOND_BRAIN] for n in body["nodes"])


def test_a_team_lead_and_a_node_admin_see_only_their_part_of_the_tree(
    client: TestClient, published: ConfigVersion
) -> None:
    lead = context(client, LEAD).json()
    assert [n["node"] for n in lead["nodes"]] == ["team-platform"]
    # The endpoints are the config's, as the config versions already show them to config.read.
    assert [e["name"] for e in lead["endpoints"]] == ["company-docs"]
    admin = context(client, NL_ADMIN).json()
    assert [n["node"] for n in admin["nodes"]] == ["opco-nl", "dept-delivery", "team-platform", "team-data"]


def test_an_auditor_of_the_tenant_reads_it_too(client: TestClient, published: ConfigVersion) -> None:
    assert [n["node"] for n in context(client, AUDITOR).json()["nodes"]] == ALL_NODES


def test_a_developer_without_config_read_is_refused(client: TestClient, published: ConfigVersion) -> None:
    assert context(client, DEV).status_code == 403
    assert client.get("/v1/context").status_code == 401


def test_before_the_first_publish_there_is_nothing_to_show(db: Session, settings: Settings) -> None:
    # Roles come from a published tree, so through the route a tenant without one answers 403; the service
    # itself answers an empty page.
    assert context_service.context(db, settings, "devleaps", lambda _: True) == {
        "version": None,
        "strict_repos": False,
        "endpoints": [],
        "nodes": [],
    }


def test_a_withdrawn_endpoint_reaches_no_node(client: TestClient, published: ConfigVersion) -> None:
    killed = client.post(
        "/v1/kill-list",
        json={"kind": "mcp", "name": "company-docs", "reason": "leaks"},
        headers=auth(OWNER),
    )
    assert killed.status_code == 201, killed.text
    body = context(client).json()
    assert body["endpoints"][0]["withdrawn"] is True
    assert all(n["endpoints"] == [] for n in body["nodes"])


def test_a_minimal_kill_switch_serves_no_endpoint_and_says_why(
    client: TestClient, published: ConfigVersion
) -> None:
    engaged = client.post(
        "/v1/config/kill-switches",
        json={"node": "team-data", "mode": "minimal", "reason": "bad release"},
        headers=auth(OWNER),
    )
    assert engaged.status_code == 201, engaged.text
    nodes = {n["node"]: n for n in context(client).json()["nodes"]}
    assert (nodes["team-data"]["via"], nodes["team-data"]["endpoints"]) == ("minimal", [])
    assert nodes["team-platform"]["endpoints"] == [SECOND_BRAIN]


def test_the_mcp_tool_answers_as_the_route_does(client: TestClient, published: ConfigVersion) -> None:
    ok, body = call(client, LEAD, "get_context")
    assert ok and body == context(client, LEAD).json()
    ok, text = call(client, DEV, "get_context")
    assert not ok and "403" in text
