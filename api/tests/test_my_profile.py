"""My profile (TEMPA-258): every person reads their own effective profile for a repo, with the why, and
replays a call against it. Scoped to the caller (OWASP ASVS V4, access control): no `user` parameter, and
none of the node-level reads a developer has no role for. The fixture config: team-platform (shop,
billing-api; grp-platform are its developers) and team-data (analytics; grp-data); `terraform apply` is a deny
rule set at the tenant."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion
from tests.auth_helpers import auth, entra_token
from tests.test_mcp_server import call
from tests.test_repo_node_scope import device_token, signing  # noqa: F401  (signing is a fixture)

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
PLATFORM_DEV = entra_token("platform@example.com", ["grp-platform"])
DATA_DEV = entra_token("data@example.com", ["grp-data"])
SHOP = "git@github.com:Devleaps/shop.git"
ANALYTICS = "github.com/Devleaps/analytics"


def mine(client: TestClient, token: str, **params: str) -> Any:
    response = client.get("/v1/me/profile", headers=auth(token), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_developer_reads_their_own_profile_with_the_why(
    client: TestClient, published: ConfigVersion
) -> None:
    body = mine(client, PLATFORM_DEV)
    assert body["node"] == "team-platform"
    assert body["matched_by"] == "default_team"
    assert body["repo"] is None
    assert body["version"] == body["profile"]["version"]
    assert [b["name"] for b in body["profile"]["policies"]["bundles"]] == ["universal", "python_uv"]
    # The why: the level that set each item, the chain per item and the source of every rule.
    assert body["chains"]["standards"]["python-fastapi"]["present"] is True
    assert body["rule_sources"]["deny"] == {"Bash(terraform apply:*)": "devleaps"}
    assert "python-fastapi" in body["sources"]["standards"]
    assert body["coverage"] is not None


def test_the_repo_picks_the_node_as_for_the_cli(client: TestClient, published: ConfigVersion) -> None:
    body = mine(client, PLATFORM_DEV, repo=SHOP)
    assert (body["node"], body["matched_by"], body["repo"]) == (
        "team-platform",
        "repo",
        "github.com/devleaps/shop",
    )
    # Another team's repo gives a developer their own team, never that team's profile (TEMPA-215).
    other = mine(client, DATA_DEV, repo=SHOP)
    assert (other["node"], other["matched_by"]) == ("team-data", "default_team")
    assert [b["name"] for b in other["profile"]["policies"]["bundles"]] == ["universal"]


def test_it_is_the_profile_the_cli_gets(
    client: TestClient,
    signing: Settings,  # noqa: F811
    published: ConfigVersion,
    db: Session,
) -> None:
    token, _ = device_token(client, db, signing, PLATFORM_DEV)
    served = client.get(
        "/v1/profile", headers=auth(token), params={"harness": "claude-code", "repo": ANALYTICS}
    )
    assert served.status_code == 200, served.text
    body = mine(client, PLATFORM_DEV, repo=ANALYTICS)
    assert body["node"] == served.headers["X-Tempa-Node"]
    assert body["profile"]["standards"] == served.json()["standards"]
    assert body["profile"]["policies"]["bundles"] == served.json()["policies"]["bundles"]


def test_recent_repos_are_the_callers_own(
    client: TestClient,
    signing: Settings,  # noqa: F811
    published: ConfigVersion,
    db: Session,
) -> None:
    token, _ = device_token(client, db, signing, DATA_DEV)
    assert client.get(
        "/v1/profile", headers=auth(token), params={"harness": "codex", "repo": ANALYTICS}
    ).is_success
    assert mine(client, DATA_DEV)["repos"] == ["github.com/devleaps/analytics"]
    # Someone else's repos never show.
    assert mine(client, PLATFORM_DEV)["repos"] == []


def test_a_user_parameter_does_not_open_someone_elses_profile(
    client: TestClient, published: ConfigVersion
) -> None:
    body = mine(client, DATA_DEV, user="platform@example.com", repo=SHOP)
    assert body["node"] == "team-data"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/nodes", None),
        ("GET", "/v1/nodes/team-platform", None),
        ("GET", "/v1/nodes/team-platform/effective", None),
        ("GET", "/v1/nodes/team-platform/effective?user=data@example.com", None),
        ("GET", "/v1/nodes/team-platform/view-as", None),
        ("POST", "/v1/nodes/team-platform/explain", {"command": "git status"}),
        ("POST", "/v1/nodes/team-platform/explain", {"command": "git status", "user": "data@example.com"}),
    ],
)
def test_a_developer_still_gets_403_on_node_level_and_tenant_wide_reads(
    client: TestClient, published: ConfigVersion, method: str, path: str, body: dict[str, Any] | None
) -> None:
    assert client.get("/v1/me", headers=auth(PLATFORM_DEV)).status_code == 200
    response = client.request(method, path, json=body, headers=auth(PLATFORM_DEV))
    assert response.status_code == 403, response.text


def test_a_config_token_has_no_profile(client: TestClient, published: ConfigVersion) -> None:
    made = client.post(
        "/v1/tenant/config-tokens", json={"name": "ci", "expires_in_days": 30}, headers=auth(OWNER)
    )
    assert made.status_code == 201, made.text
    token = made.json()["token"]
    assert client.get("/v1/me/profile", headers=auth(token)).status_code == 403
    assert client.post("/v1/me/explain", json={"command": "ls"}, headers=auth(token)).status_code == 403


def test_without_a_published_config_it_says_so(client: TestClient, db: Session) -> None:
    response = client.get("/v1/me/profile", headers=auth(PLATFORM_DEV))
    assert response.status_code == 503
    assert "published" in response.json()["detail"]


def test_without_a_sign_in_it_is_401(client: TestClient, published: ConfigVersion) -> None:
    assert client.get("/v1/me/profile").status_code == 401
    assert client.post("/v1/me/explain", json={"command": "ls"}).status_code == 401


# --- explain against my own profile


def explain(client: TestClient, token: str, body: dict[str, Any]) -> Any:
    response = client.post("/v1/me/explain", json=body, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("command", ["pip install x", "git status", "terraform apply"])
def test_explain_decides_as_decide_for_the_caller(
    client: TestClient,
    signing: Settings,  # noqa: F811
    published: ConfigVersion,
    db: Session,
    command: str,
) -> None:
    token, _ = device_token(client, db, signing, DATA_DEV)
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
    body = explain(client, DATA_DEV, {"command": command, "repo": SHOP})
    for field in ("decision", "reason", "policy_ids", "bundle_version"):
        assert body["decision"][field] == decided.json()[field]
    assert body["node"] == "team-data"
    assert body["user"] is None
    assert [b["name"] for b in body["bundles"]] == ["universal"]
    assert body["trace"]["path"] == "shell_rules"


def test_explain_a_tool_with_its_input(client: TestClient, published: ConfigVersion) -> None:
    body = explain(client, PLATFORM_DEV, {"tool": "Read", "input": {"file_path": "/workspace/app.py"}})
    assert body["node"] == "team-platform"
    assert body["decision"]["decision"] == "allow"


def test_explain_refuses_someone_elses_view(client: TestClient, published: ConfigVersion) -> None:
    response = client.post(
        "/v1/me/explain",
        json={"command": "git status", "user": "platform@example.com"},
        headers=auth(DATA_DEV),
    )
    assert response.status_code == 422


def test_the_mcp_tools_give_a_developer_their_own_and_nothing_more(
    client: TestClient, published: ConfigVersion
) -> None:
    ok, body = call(client, DATA_DEV, "get_my_profile", repo=SHOP)
    assert ok, body
    assert (body["node"], body["matched_by"]) == ("team-data", "default_team")
    ok, body = call(client, DATA_DEV, "explain_my_decision", command="pip install x")
    assert ok, body
    # team-platform's python_uv would deny; team-data has only universal, so its default asks.
    assert body["decision"]["decision"] == "ask" and body["node"] == "team-data"
    ok, text = call(client, DATA_DEV, "get_effective_profile", node="team-platform")
    assert not ok and "403" in text
    ok, text = call(
        client, DATA_DEV, "explain_decision", node="team-data", command="ls", user="data@example.com"
    )
    assert not ok and "403" in text


def test_explain_needs_one_event(client: TestClient, published: ConfigVersion) -> None:
    response = client.post("/v1/me/explain", json={"repo": SHOP}, headers=auth(DATA_DEV))
    assert response.status_code == 422
