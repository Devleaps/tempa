"""A repo chooses a node only within the caller's own part of the tree (TEMPA-215, SEC-A5).

The fixture config: team-platform (shop, grp-platform) and team-data (analytics, grp-data) are siblings under
opco-nl. A developer of team-data who names shop as their repo must not get team-platform's profile, its
policies or its MCP credentials.
"""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, Profile, User
from tempa_api.profile import UserContext, may_use_node, resolve_node
from tempa_api.services import profiles
from tempa_api.telemetry.token import verify
from tempa_config import load_and_validate
from tempa_config.model import ConfigModel
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE
from tests.test_signed_profiles import TEST_KEY

SHOP = "git@github.com:Devleaps/shop.git"
ANALYTICS = "github.com/Devleaps/analytics"
DATA_DEV = entra_token("data@example.com", ["grp-data"])
PLATFORM_DEV = entra_token("platform@example.com", ["grp-platform"])
NL_ADMIN = entra_token("nl-admin@example.com", ["grp-nl-admins"])
OWNER = entra_token("owner@example.com", ["grp-platform-owners"])


def fixture_model() -> ConfigModel:
    model, issues = load_and_validate(CONFIG_FIXTURE)
    assert model is not None, issues
    return model


# --- the rule, pure ---------------------------------------------------------------------------------------


def test_a_repo_of_another_team_does_not_choose_the_node() -> None:
    model = fixture_model()
    data_dev = UserContext(member_nodes=frozenset({"team-data"}), default_node="team-data")
    node, how = resolve_node(model, data_dev, SHOP)
    assert (node.id, how) == ("team-data", "default_team")


def test_a_repo_in_the_users_subtree_chooses_the_node() -> None:
    model = fixture_model()
    assert resolve_node(model, UserContext(member_nodes=frozenset({"team-platform"})), SHOP)[1] == "repo"
    # A role higher up covers the subtree: the opco admin, the tenant's platform owner.
    assert (
        resolve_node(model, UserContext(member_nodes=frozenset({"opco-nl"})), SHOP)[0].id == "team-platform"
    )
    assert (
        resolve_node(model, UserContext(member_nodes=frozenset({"devleaps"})), ANALYTICS)[0].id == "team-data"
    )


@pytest.mark.parametrize(
    ("user", "allowed"),
    [
        (UserContext(member_nodes=frozenset()), False),
        (UserContext(member_nodes=frozenset({"team-data"})), False),
        (UserContext(member_nodes=frozenset({"opco-sr"})), False),
        (UserContext(member_nodes=frozenset(), default_node="team-platform"), True),
        (UserContext(member_nodes=frozenset(), groups=frozenset({"grp-platform-leads"})), True),
        (UserContext(member_nodes=frozenset(), groups=frozenset({"grp-nl-admins"})), True),
        (UserContext(member_nodes=frozenset(), groups=frozenset({"grp-data"})), False),
        (UserContext(member_nodes=frozenset({"dept-delivery"})), True),
        (UserContext(), True),  # no check: an admin's preview of a node
    ],
)
def test_may_use_node(user: UserContext, allowed: bool) -> None:
    assert may_use_node(fixture_model(), user, "team-platform") is allowed


def test_no_role_anywhere_falls_back_to_the_tenant_default() -> None:
    model = fixture_model()
    node, how = resolve_node(model, UserContext(member_nodes=frozenset()), ANALYTICS)
    assert (node.id, how) == ("team-platform", "tenant_default")


# --- through the API --------------------------------------------------------------------------------------


@pytest.fixture
def signing(settings: Settings) -> Settings:
    settings.signing_private_key = TEST_KEY["private_seed"]
    settings.signing_key_id = TEST_KEY["key_id"]
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    return settings


def device_token(client: TestClient, db: Session, settings: Settings, entra: str) -> tuple[str, uuid.UUID]:
    me = client.get("/v1/me", headers=auth(entra)).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    device = Device(user_id=user.id, name="laptop", login_provider="entra")  # Entra groups: TEMPA-212
    db.add(device)
    db.commit()
    token = issue_access_token(settings, user_id=user.id, device_id=device.id, tenant_id="devleaps")
    return token, user.id


def profile(client: TestClient, token: str, repo: str) -> Any:
    return client.get("/v1/profile", headers=auth(token), params={"harness": "claude-code", "repo": repo})


def test_another_teams_repo_gets_the_callers_own_profile(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token, _ = device_token(client, db, signing, DATA_DEV)
    response = profile(client, token, SHOP)
    assert response.status_code == 200, response.text
    assert response.headers["X-Tempa-Node"] == "team-data"
    assert response.headers["X-Tempa-Matched-By"] == "default_team"
    assert [b["name"] for b in response.json()["policies"]["bundles"]] == ["universal"]


def test_own_and_higher_roles_still_follow_the_repo(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    for entra, repo, node in [
        (PLATFORM_DEV, SHOP, "team-platform"),
        (NL_ADMIN, ANALYTICS, "team-data"),
        (OWNER, ANALYTICS, "team-data"),
    ]:
        token, _ = device_token(client, db, signing, entra)
        response = profile(client, token, repo)
        assert response.status_code == 200, response.text
        assert (response.headers["X-Tempa-Node"], response.headers["X-Tempa-Matched-By"]) == (node, "repo")


def test_a_cached_profile_of_another_teams_node_is_not_served(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    """A profile cached before the rule (or before a role was taken away) is resolved again."""
    platform, platform_id = device_token(client, db, signing, PLATFORM_DEV)
    assert profile(client, platform, SHOP).headers["X-Tempa-Node"] == "team-platform"
    data, data_id = device_token(client, db, signing, DATA_DEV)
    stale = db.scalar(select(Profile).where(Profile.user_id == platform_id))
    assert stale is not None
    db.add(
        Profile(
            user_id=data_id,
            repo=stale.repo,
            harness=stale.harness,
            config_version_id=stale.config_version_id,
            node_id=stale.node_id,
            body=stale.body,
        )
    )
    db.commit()
    response = profile(client, data, SHOP)
    assert response.headers["X-Tempa-Node"] == "team-data"
    db.expire_all()
    cached = db.scalars(select(Profile).where(Profile.user_id == data_id)).all()
    assert [row.body["profile"]["node"]["id"] for row in cached] == ["team-data"]


def test_decide_uses_the_callers_own_node_for_another_teams_repo(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token, _ = device_token(client, db, signing, DATA_DEV)
    event = {
        "type": "tool.pre",
        "harness": "claude-code",
        "harness_version": "test",
        "session_id": "s1",
        "cwd": "/work",
        "tool": {"name": "Bash", "input": {"command": "pip install x"}},
        "repo": "github.com/devleaps/shop",
    }
    response = client.post("/v1/decide", json=event, headers=auth(token))
    assert response.status_code == 200, response.text
    # team-platform's python_uv bundle would deny; team-data only has universal, so the default asks.
    assert response.json()["decision"] == "ask"


def test_mcp_session_checks_the_node_again_before_revealing_credentials(
    client: TestClient,
    signing: Settings,
    published: ConfigVersion,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even if resolution were to hand out another team's node, the credentials stay put."""
    signing.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer orq-key")}}
    signing.mcp_urls = {"company-docs": "https://mcp.orq.ai/v1/devleaps/company-docs"}  # TEMPA-220
    token, _ = device_token(client, db, signing, DATA_DEV)
    model = fixture_model()
    monkeypatch.setattr(profiles, "resolve_node", lambda *_: (model.nodes["team-platform"], "repo"))
    response = client.post(
        "/v1/mcp/session", json={"endpoint": "company-docs", "repo": SHOP}, headers=auth(token)
    )
    assert response.status_code == 403
    assert "orq-key" not in response.text
    monkeypatch.undo()
    ok = client.post("/v1/mcp/session", json={"endpoint": "company-docs", "repo": SHOP}, headers=auth(token))
    assert ok.status_code == 200, ok.text


# --- /v1/repos/resolve ------------------------------------------------------------------------------------


def resolve(client: TestClient, token: str, remote: str) -> Any:
    response = client.get("/v1/repos/resolve", params={"remote": remote}, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


def test_repo_resolve_answers_another_teams_repo_like_an_unregistered_one(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    data, _ = device_token(client, db, signing, DATA_DEV)
    other_team = resolve(client, data, SHOP)
    unknown = resolve(client, data, "github.com/someone/else")
    assert other_team == {
        "tenant": "devleaps",
        "repo": "github.com/devleaps/shop",
        "registered": False,
        "node": None,
        "strict_repos": False,
    }
    assert unknown | {"repo": None} == other_team | {"repo": None}
    assert resolve(client, data, ANALYTICS) | {"repo": None} == {
        "tenant": "devleaps",
        "repo": None,
        "registered": True,
        "node": "team-data",
        "strict_repos": False,
    }
    assert resolve(client, OWNER, SHOP)["node"] == "team-platform"  # tree.read on the whole tenant


def test_the_telemetry_token_gets_the_callers_own_node(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    secret = "telemetry-secret-0123456789abcdef-0123456789"
    signing.telemetry_token_secret = SecretStr(secret)
    token, _ = device_token(client, db, signing, DATA_DEV)
    response = client.post("/v1/telemetry/token", json={"repo": SHOP}, headers=auth(token))
    assert response.status_code == 200, response.text
    claims = verify(response.json()["token"], secret=secret, issuer="https://tempa.test")
    assert (claims.node, claims.team) == ("team-data", "team-data")


def test_repo_resolve_is_rate_limited(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    signing.limit_profile_device_per_minute = 2
    data, _ = device_token(client, db, signing, DATA_DEV)
    codes = [
        client.get("/v1/repos/resolve", params={"remote": SHOP}, headers=auth(data)).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


# --- config tokens have no profile (S25) ------------------------------------------------------------------


def test_a_config_token_gets_403_not_500_on_profile_and_decide(
    client: TestClient, signing: Settings, published: ConfigVersion
) -> None:
    made = client.post("/v1/tenant/config-tokens", json={"name": "ci"}, headers=auth(OWNER))
    assert made.status_code == 201, made.text
    bearer = {"Authorization": f"Bearer {made.json()['token']}"}
    got = client.get("/v1/profile", params={"harness": "claude-code"}, headers=bearer)
    assert got.status_code == 403, got.text
    event = {
        "type": "tool.pre",
        "harness": "claude-code",
        "harness_version": "test",
        "session_id": "s1",
        "cwd": "/work",
        "tool": {"name": "Bash", "input": {"command": "ls"}},
    }
    decided = client.post("/v1/decide", json=event, headers=bearer)
    assert decided.status_code == 403, decided.text
    assert resolve_as(client, bearer)["node"] is None


def resolve_as(client: TestClient, headers: dict[str, str]) -> Any:
    response = client.get("/v1/repos/resolve", params={"remote": SHOP}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# --- the root rule for strict mode (TEMPA-290) -------------------------------------------------------------

ROOT_ONLY = {"X-Tempa-Root-Only": "1"}


def test_the_root_rule_serves_the_tenant_root_without_mcp_or_telemetry(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token, _ = device_token(client, db, signing, PLATFORM_DEV)
    for repo in ("github.com/someone/else", SHOP):  # unregistered, and registered (an unchosen claim)
        response = client.get(
            "/v1/profile",
            headers=auth(token) | ROOT_ONLY,
            params={"harness": "claude-code", "repo": repo},
        )
        assert response.status_code == 200, response.text
        assert (response.headers["X-Tempa-Node"], response.headers["X-Tempa-Matched-By"]) == (
            "devleaps",
            "root",
        )
        body = response.json()
        assert body["node"]["id"] == "devleaps"
        assert body["mcp"] == []
        assert body["telemetry"] == {"enabled": False, "log_prompts": False, "log_tool_details": False}
    # Without the header nothing changes: the repo picks the node, and the root profile was not cached.
    plain = profile(client, token, SHOP)
    assert (plain.headers["X-Tempa-Node"], plain.headers["X-Tempa-Matched-By"]) == ("team-platform", "repo")
    assert plain.json()["mcp"] != []
    assert db.scalars(select(Profile.repo)).all() == ["github.com/devleaps/shop"]


def test_decide_follows_the_root_rule(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    token, _ = device_token(client, db, signing, PLATFORM_DEV)
    event = {
        "type": "tool.pre",
        "harness": "claude-code",
        "harness_version": "test",
        "session_id": "s1",
        "cwd": "/work",
        "tool": {"name": "Bash", "input": {"command": "pip install x"}},
        "repo": "github.com/devleaps/shop",
    }
    team = client.post("/v1/decide", json=event, headers=auth(token))
    assert team.json()["decision"] == "deny"  # team-platform's python_uv bundle
    root = client.post("/v1/decide", json=event, headers=auth(token) | ROOT_ONLY)
    assert root.status_code == 200, root.text
    assert root.json()["decision"] == "ask"  # only the root's guardrails apply


def test_the_root_rule_gives_no_mcp_session_or_telemetry_token(
    client: TestClient, signing: Settings, published: ConfigVersion, db: Session
) -> None:
    signing.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer orq-key")}}
    signing.mcp_urls = {"company-docs": "https://mcp.orq.ai/v1/devleaps/company-docs"}
    signing.telemetry_token_secret = SecretStr("telemetry-secret-0123456789abcdef-xyz")
    token, _ = device_token(client, db, signing, PLATFORM_DEV)
    request = {"endpoint": "company-docs", "repo": SHOP}
    refused = client.post("/v1/mcp/session", json=request, headers=auth(token) | ROOT_ONLY)
    assert refused.status_code == 403 and "orq-key" not in refused.text
    assert client.post("/v1/mcp/session", json=request, headers=auth(token)).status_code == 200
    no_token = client.post("/v1/telemetry/token", json={"repo": SHOP}, headers=auth(token) | ROOT_ONLY)
    assert no_token.status_code == 403
    assert client.post("/v1/telemetry/token", json={"repo": SHOP}, headers=auth(token)).status_code == 200
    bad = client.get(
        "/v1/profile", headers=auth(token) | {"X-Tempa-Root-Only": "yes"}, params={"harness": "claude-code"}
    )
    assert bad.status_code == 400
