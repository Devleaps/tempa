"""The Privacy page of a tenant (TEMPA-292): what its telemetry keeps per node, its retention and the purge,
for platform owners and auditors of the whole tenant."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion
from tempa_api.db.rls import bind_tenant
from tempa_api.services import privacy as privacy_service
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_mcp_server import call
from tests.test_repo_node_scope import device_token

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
DEV = entra_token("dev@example.com", ["grp-platform"])
NL_AUDITOR_EMAIL = "nl-audit@example.com"


def node_auditor(client: TestClient) -> str:
    """An auditor of opco-nl only: a manual role a platform owner gave someone who had signed in."""
    token = entra_token(NL_AUDITOR_EMAIL)
    assert client.get("/v1/me", headers=auth(token)).status_code == 200
    body = {"email": NL_AUDITOR_EMAIL, "role": "auditor"}
    granted = client.post("/v1/nodes/opco-nl/members", json=body, headers=auth(OWNER))
    assert granted.status_code == 200, granted.text
    return token


DPIA = "https://atlas.example.com/doc/dpia-work-board"
NODES = {"devleaps", "opco-nl", "dept-delivery", "team-platform", "team-data", "opco-sr"}


def privacy(client: TestClient, token: str = OWNER) -> Any:
    return client.get("/v1/tenant/privacy", headers=auth(token))


def append(path: Path, text: str) -> None:
    path.write_text(path.read_text() + text)


@pytest.fixture
def switched(db: Session, tmp_path: Path) -> ConfigVersion:
    """The fixture config with prompts and tool details on for team-data, the work board named on
    team-platform after a DPIA, and an account policy on opco-nl."""
    repo = tmp_path / "config"
    shutil.copytree(CONFIG_FIXTURE, repo)
    nodes = repo / "nodes" / "opco-nl"
    append(
        nodes / "team-data" / "node.yaml",
        "settings:\n"
        "  log_prompts: { mode: open, value: true }\n"
        "  log_tool_details: { mode: open, value: true }\n",
    )
    # Both node files end in their `settings:` block.
    append(
        nodes / "dept-delivery" / "team-platform" / "node.yaml",
        f"  work_board: {{ mode: open, value: {{ visibility: named, approved_ref: '{DPIA}' }} }}\n",
    )
    append(
        nodes / "node.yaml",
        "  account_policy: { mode: open, value: { allowed_kinds: [api_key, team_or_enterprise], "
        "on_violation: block } }\n",
    )
    return publish_config(db, repo, sha="privacy1")


def test_a_platform_owner_sees_each_nodes_switches(client: TestClient, switched: ConfigVersion) -> None:
    response = privacy(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tenant"] == "devleaps" and body["live_version"] == "privacy1"
    nodes = {n["node"]: n for n in body["nodes"]}
    assert set(nodes) == NODES
    assert [n["path"] for n in body["nodes"]] == sorted(n["path"] for n in body["nodes"])
    data, platform, root = nodes["team-data"], nodes["team-platform"], nodes["devleaps"]
    assert (data["telemetry"], data["prompts"], data["tool_details"]) == (True, True, True)
    assert (platform["prompts"], platform["tool_details"]) == (False, False)
    assert root == root | {"path": "devleaps", "kind": "tenant", "telemetry": True, "prompts": False}
    assert (platform["work_board"], platform["approved_ref"]) == ("named", DPIA)
    assert (data["work_board"], data["approved_ref"]) == ("team", None)
    # The account policy is inherited below the node that sets it; elsewhere it is the default.
    policy = {"allowed_kinds": ["api_key", "team_or_enterprise"], "on_violation": "block"}
    assert nodes["opco-nl"]["account_policy"] == nodes["opco-nl"]["account_policy"] | policy
    assert data["account_policy"] == nodes["opco-nl"]["account_policy"]
    assert nodes["opco-sr"]["account_policy"]["on_violation"] == "inform"


def test_the_retention_is_the_one_that_applies(client: TestClient, published: ConfigVersion) -> None:
    """The same retention as the tenant's settings answer, the plan's cap included (TEMPA-285; the cap per
    plan is tested in test_telemetry_retention.py). The home tenant keeps the installation's default."""
    retention = privacy(client).json()["retention"]
    assert retention == client.get("/v1/tenant/settings", headers=auth(OWNER)).json()["retention"]
    assert retention == retention | {
        "events_days": 90,
        "aggregates_days": 396,
        "plan_days": None,
        "exempt": True,
    }


def test_it_says_whether_the_purge_deletes(
    client: TestClient, published: ConfigVersion, settings: Settings
) -> None:
    """The daily purge only deletes with a telemetry store that may delete (docs/telemetry.md, Retention)."""
    assert privacy(client).json()["purge"] == {"every_hours": 24, "deletes": False}
    settings.clickhouse_url = "http://clickhouse.example.com:8123"
    settings.clickhouse_writer_user = "tempa_writer"
    assert privacy(client).json()["purge"] == {"every_hours": 24, "deletes": True}
    settings.telemetry_retention_purge_hours = 0
    assert privacy(client).json()["purge"] == {"every_hours": 0, "deletes": False}


def test_without_a_live_config_there_are_no_nodes(db: Session) -> None:
    bind_tenant(db, "devleaps")
    assert privacy_service.nodes(db, "devleaps", datetime.now(UTC)) == (None, [])


def test_an_auditor_of_the_whole_tenant_reads_it(client: TestClient, switched: ConfigVersion) -> None:
    response = privacy(client, AUDITOR)
    assert response.status_code == 200, response.text
    assert {n["node"] for n in response.json()["nodes"]} == NODES


def test_who_is_refused(
    client: TestClient, published: ConfigVersion, db: Session, settings: Settings
) -> None:
    """A node admin, a team lead, a developer and an auditor of one opco are refused, and so is a device token
    of a platform owner (`evidence.read` stays in the browser, TEMPA-288)."""
    for token in (NL_ADMIN, LEAD, DEV, node_auditor(client)):
        assert privacy(client, token).status_code == 403
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    owner_device, _ = device_token(client, db, settings, OWNER)
    assert privacy(client, owner_device).status_code == 403
    assert client.get("/v1/tenant/privacy").status_code == 401


def test_the_mcp_tool_gives_the_same_answer(client: TestClient, switched: ConfigVersion) -> None:
    ok, body = call(client, OWNER, "get_privacy")
    assert ok, body
    assert {n["node"] for n in body["nodes"]} == NODES
    for token in (LEAD, DEV, entra_token("someone@example.com", [])):
        ok, text = call(client, token, "get_privacy")
        assert not ok and "403" in text
