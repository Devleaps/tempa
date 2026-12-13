"""Why on the live node page (TEMPA-273): the chain per item and the source of every permission rule in the
effective profile, explain against live, the people to view a node as, counts per node and the fleet of one
node. The fixture config: team-platform and team-data under opco-nl; tdd-workflow is added at the tenant and
removed at team-platform."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tempa_api.services.node_counts import Person, subtree_counts
from tests.auth_helpers import auth, entra_token
from tests.test_repo_node_scope import device_token, signing  # noqa: F401  (signing is a fixture)

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
NL_ADMIN = entra_token("nl-admin@example.com", ["grp-nl-admins"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
PLATFORM_DEV = entra_token("platform@example.com", ["grp-platform"])
DATA_DEV = entra_token("data@example.com", ["grp-data"])
AUDITOR = entra_token("auditor@example.com", ["grp-auditors"])
STANDARDS = entra_token("standards@example.com", [])

PLATFORM = "devleaps.opco-nl.dept-delivery.team-platform"


def sign_in(client: TestClient, *tokens: str) -> None:
    for token in tokens:
        assert client.get("/v1/me", headers=auth(token)).status_code == 200


def effective(client: TestClient, token: str, node: str) -> Any:
    response = client.get(f"/v1/nodes/{node}/effective", headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


# --- the chain and the rule sources


def test_an_item_added_at_the_tenant_and_removed_lower_shows_both_steps(
    client: TestClient, published: ConfigVersion
) -> None:
    body = effective(client, OWNER, "team-platform")
    tdd = body["chains"]["skills"]["tdd-workflow"]
    assert tdd == {
        "present": False,
        "steps": [
            {"node": "devleaps", "action": "added", "mode": "open"},
            {"node": PLATFORM, "action": "removed", "mode": "extendable"},
        ],
    }
    assert "tdd-workflow" not in [s["name"] for s in body["profile"]["skills"]]
    assert body["chains"]["standards"]["python-fastapi"]["steps"] == [
        {"node": PLATFORM, "action": "added", "mode": "extendable"}
    ]
    assert body["chains"]["settings"]["sync_interval"]["steps"] == [
        {"node": "devleaps", "action": "set", "mode": "open"},
        {"node": PLATFORM, "action": "overridden", "mode": "open"},
    ]


def test_every_permission_rule_names_the_node_that_set_it(
    client: TestClient, published: ConfigVersion
) -> None:
    body = effective(client, LEAD, "team-platform")
    permissions = body["profile"]["permissions"]
    sources = body["rule_sources"]
    for kind in ("allow", "ask", "deny"):
        assert set(sources[kind]) == set(permissions[kind])
    assert sources["deny"] == {"Bash(terraform apply:*)": "devleaps"}
    assert sources["ask"] == {"Bash(git push:*)": PLATFORM}


# --- explain against live


@pytest.mark.parametrize("command", ["pip install x", "git status", "terraform apply", "rm -rf build"])
def test_explain_on_live_decides_as_decide(
    client: TestClient,
    signing: Settings,  # noqa: F811
    published: ConfigVersion,
    db: Session,
    command: str,
) -> None:
    token, _ = device_token(client, db, signing, PLATFORM_DEV)
    event = {
        "type": "tool.pre",
        "harness": "claude-code",
        "harness_version": "test",
        "session_id": "s1",
        "cwd": "/workspace",
        "tool": {"name": "Bash", "input": {"command": command}},
        "repo": "github.com/devleaps/shop",
    }
    decided = client.post("/v1/decide", json=event, headers=auth(token))
    assert decided.status_code == 200, decided.text
    explained = client.post(
        "/v1/nodes/team-platform/explain",
        json={"command": command, "user": "platform@example.com"},
        headers=auth(LEAD),
    )
    assert explained.status_code == 200, explained.text
    body = explained.json()
    for field in ("decision", "reason", "policy_ids", "bundle_version"):
        assert body["decision"][field] == decided.json()[field]
    assert body["trace"]["path"] == "shell_rules"
    assert [b["name"] for b in body["trace"]["bundles"]] == ["universal", "python_uv"]


def test_explain_a_tool_with_its_input(client: TestClient, published: ConfigVersion) -> None:
    response = client.post(
        "/v1/nodes/team-platform/explain",
        json={"tool": "Read", "input": {"file_path": "/workspace/app.py"}},
        headers=auth(LEAD),
    )
    assert response.status_code == 200, response.text
    assert response.json()["decision"]["decision"] == "allow"
    assert response.json()["trace"]["kind"] == "read"


@pytest.mark.parametrize(
    "body",
    [{}, {"tool": "Bash", "command": "ls"}, {"command": ""}, {"command": "x" * 10_001}],
)
def test_explain_needs_exactly_one_event(
    client: TestClient, published: ConfigVersion, body: dict[str, Any]
) -> None:
    response = client.post("/v1/nodes/team-platform/explain", json=body, headers=auth(LEAD))
    assert response.status_code == 422


def test_explain_outside_the_callers_scope_is_refused(client: TestClient, published: ConfigVersion) -> None:
    response = client.post("/v1/nodes/team-data/explain", json={"command": "ls"}, headers=auth(LEAD))
    assert response.status_code == 403


# --- view as


def emails(response: Any) -> dict[str, tuple[str | None, str | None]]:
    assert response.status_code == 200, response.text
    return {p["email"]: (p["via"], p["default_node"]) for p in response.json()["people"]}


def test_view_as_offers_the_nodes_and_the_inherited_members(
    client: TestClient, published: ConfigVersion
) -> None:
    sign_in(client, OWNER, NL_ADMIN, LEAD, PLATFORM_DEV, DATA_DEV, AUDITOR)
    found = emails(client.get("/v1/nodes/team-platform/view-as", headers=auth(OWNER)))
    assert found["platform@example.com"] == ("team-platform", "team-platform")
    assert found["lead@example.com"][0] == "team-platform"
    assert found["nl-admin@example.com"][0] == "opco-nl"
    assert found["owner@example.com"][0] == "devleaps"
    assert "data@example.com" not in found


def test_view_as_offers_members_only_within_the_viewers_scope(
    client: TestClient, published: ConfigVersion
) -> None:
    sign_in(client, OWNER, NL_ADMIN, LEAD, PLATFORM_DEV, AUDITOR)
    # The NL admin reads members of opco-nl and below, not of the tenant: no platform owners or auditors.
    by_admin = emails(client.get("/v1/nodes/team-platform/view-as", headers=auth(NL_ADMIN)))
    assert {"platform@example.com", "lead@example.com", "nl-admin@example.com"} <= set(by_admin)
    assert not {"owner@example.com", "auditor@example.com"} & set(by_admin)
    # The team lead reads the team only.
    by_lead = emails(client.get("/v1/nodes/team-platform/view-as", headers=auth(LEAD)))
    assert set(by_lead) == {"platform@example.com", "lead@example.com"}


@pytest.mark.parametrize(
    ("token", "node", "status"),
    [
        (LEAD, "team-data", 403),
        (LEAD, "opco-nl", 403),
        (PLATFORM_DEV, "team-platform", 403),
        (OWNER, "no-such-node", 404),
    ],
)
def test_view_as_is_refused_outside_the_scope(
    client: TestClient, published: ConfigVersion, token: str, node: str, status: int
) -> None:
    assert client.get(f"/v1/nodes/{node}/view-as", headers=auth(token)).status_code == status


# --- counts per node and the fleet of one node


def test_subtree_counts_add_up_along_the_path() -> None:
    team, other = ("t", "o", "a"), ("t", "o", "b")
    found = subtree_counts(
        [Person(team, 2, True), Person(team, 0, False), Person(other, 1, False), Person(other, 1, True)]
    )
    assert found[team] == {"people": 2, "devices": 2, "enrolled": 1, "enrolment_rate": 0.5}
    assert found[("t", "o")] == {"people": 4, "devices": 4, "enrolled": 2, "enrolment_rate": 0.5}
    assert found[("t",)] == found[("t", "o")]
    assert subtree_counts([]) == {}


def add_device(db: Session, email: str, *, seen: timedelta | None, revoked: bool = False) -> None:
    user = db.scalar(select(User).where(User.email == email))
    assert user is not None
    now = datetime.now(UTC)
    db.add(
        Device(
            user_id=user.id,
            name=f"zz-test-live-why-{uuid.uuid4().hex[:6]}",
            last_seen_at=now - seen if seen is not None else None,
            revoked_at=now if revoked else None,
        )
    )
    db.commit()


def counts(client: TestClient, token: str) -> dict[str, Any]:
    response = client.get("/v1/nodes", params={"counts": "true"}, headers=auth(token))
    assert response.status_code == 200, response.text
    return {n["id"]: n["counts"] for n in response.json()["nodes"]}


def test_tree_rows_count_people_devices_and_the_enrolled_on_the_server(
    client: TestClient, published: ConfigVersion, db: Session
) -> None:
    sign_in(client, OWNER, PLATFORM_DEV, DATA_DEV)
    add_device(db, "platform@example.com", seen=timedelta(minutes=5))
    add_device(db, "platform@example.com", seen=timedelta(days=60))
    add_device(db, "data@example.com", seen=timedelta(days=60))
    add_device(db, "data@example.com", seen=timedelta(minutes=5), revoked=True)
    found = counts(client, OWNER)
    assert found["team-platform"] == {"people": 1, "devices": 2, "enrolled": 1, "enrolment_rate": 1.0}
    assert found["team-data"] == {"people": 1, "devices": 1, "enrolled": 0, "enrolment_rate": 0.0}
    assert found["opco-nl"] == {"people": 2, "devices": 3, "enrolled": 1, "enrolment_rate": 0.5}
    assert found["opco-sr"] == {"people": 0, "devices": 0, "enrolled": 0, "enrolment_rate": None}
    # The owner's default team is the tenant default only when Entra gave none: not counted then.
    assert found["devleaps"]["people"] >= 2


def test_counts_only_where_the_viewer_may_read_kpis(client: TestClient, published: ConfigVersion) -> None:
    sign_in(client, OWNER, LEAD, STANDARDS)
    assert counts(client, LEAD)["team-platform"] is not None
    granted = client.post(
        "/v1/nodes/opco-nl/members",
        json={"email": "standards@example.com", "role": "standards_owner"},
        headers=auth(OWNER),
    )
    assert granted.status_code == 200, granted.text
    # A standards owner reads the tree, not the KPIs: no counts.
    found = counts(client, STANDARDS)
    assert found and all(c is None for c in found.values())
    # Without counts the tree is as before.
    plain = client.get("/v1/nodes", headers=auth(LEAD)).json()["nodes"]
    assert all("counts" not in n for n in plain)


def test_the_fleet_of_one_node(client: TestClient, published: ConfigVersion, db: Session) -> None:
    sign_in(client, OWNER, PLATFORM_DEV, DATA_DEV)
    add_device(db, "platform@example.com", seen=timedelta(minutes=5))
    add_device(db, "data@example.com", seen=timedelta(minutes=5))

    def fleet(token: str, node: str) -> Any:
        return client.get("/v1/devices", params={"node": node}, headers=auth(token))

    assert {d["user"] for d in fleet(OWNER, "team-data").json()["devices"]} == {"data@example.com"}
    assert {d["user"] for d in fleet(OWNER, "opco-nl").json()["devices"]} == {
        "data@example.com",
        "platform@example.com",
    }
    assert {d["user"] for d in fleet(LEAD, "team-platform").json()["devices"]} == {"platform@example.com"}
    assert fleet(LEAD, "team-data").status_code == 403
    assert fleet(LEAD, "opco-nl").status_code == 403
    assert fleet(OWNER, "no-such-node").status_code == 404
