"""Profile resolver (TEMPA-008): node resolution, mode inheritance, the why trace and the kill list."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tempa_api.profile import KilledAsset, UserContext, minimal, normalize_remote, resolve, resolve_node
from tempa_api.schema.profile import Profile
from tempa_config import load_and_validate
from tempa_config.model import (
    AssetDef,
    BundleDef,
    ConfigModel,
    GroupBinding,
    McpDef,
    NodeDef,
    TenantDef,
    parse_settings,
)

NOW = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)
V = "abc123"
FIXTURE = Path(__file__).parent / "fixtures" / "config" / "valid"


def asset(name: str) -> AssetDef:
    return AssetDef(name=name, content=f"# {name}\n", content_hash=f"sha256:{name}", source=f"{name}.md")


def model(
    tenant: dict[str, Any] | None = None,
    opco: dict[str, Any] | None = None,
    team: dict[str, Any] | None = None,
    project: dict[str, Any] | None = None,
    nodes_extra: dict[str, dict[str, Any]] | None = None,
) -> ConfigModel:
    """tenant → opco → team → project, each with the given settings block."""
    levels = [("devleaps", "tenant", tenant), ("opco", "opco", opco), ("team", "team", team)]
    if project is not None:
        levels.append(("project", "project", project))
    nodes: dict[str, NodeDef] = {}
    path: list[str] = []
    for node_id, kind, settings in levels:
        path = [*path, node_id]
        nodes[node_id] = NodeDef(
            id=node_id,
            kind=kind,
            name=node_id,
            parent=path[-2] if len(path) > 1 else None,
            path=path,
            settings=parse_settings(settings or {}),
            source=f"{node_id}.yaml",
            **(nodes_extra or {}).get(node_id, {}),
        )
    names = ["a", "b", "c", "d"]
    return ConfigModel(
        tenant=TenantDef(
            id="devleaps", name="Devleaps", default_node="team", profile_ttl_seconds=3600, retention_days={}
        ),
        nodes=nodes,
        standards={n: asset(n) for n in names},
        skills={n: asset(n) for n in names},
        commands={n: asset(n) for n in names},
        agents={n: asset(n) for n in names},
        mcp={
            n: McpDef(
                name=n, url=f"https://mcp/{n}", auth="tempa-device", tools=None, content_hash="h", source="m"
            )
            for n in names
        },
        policies={n: BundleDef(name=n, files={"x.rego": f"package {n}"}, content_hash="h") for n in names},
    )


def run(m: ConfigModel, **kwargs: Any) -> Profile:
    kwargs.setdefault("user", UserContext(id="u1"))
    kwargs.setdefault("repo", None)
    return resolve(m, version=V, now=NOW, **kwargs).profile


def names(items: list[Any]) -> list[str]:
    return [i.name for i in items]


def whys(items: list[Any]) -> dict[str, tuple[str, str]]:
    return {i.name: (i.why.node, i.why.mode) for i in items}


# --- node resolution -------------------------------------------------------------------------------------


def test_repo_registry_wins() -> None:
    m = model(project={}, nodes_extra={"project": {"repos": ["github.com/Devleaps/shop"]}})
    node, how = resolve_node(m, UserContext(), "git@github.com:Devleaps/Shop.git")
    assert (node.id, how) == ("project", "repo")


def test_user_default_team_when_repo_unknown() -> None:
    m = model(nodes_extra={"opco": {"groups": [GroupBinding(id="g-opco", default=True)]}})
    node, how = resolve_node(m, UserContext(groups=frozenset({"g-opco"})), "github.com/other/unknown")
    assert (node.id, how) == ("opco", "default_team")


def test_tenant_default_for_unknown_repo_and_user() -> None:
    node, how = resolve_node(model(), UserContext(), "github.com/other/unknown")
    assert (node.id, how) == ("team", "tenant_default")


def test_non_git_directory_uses_default() -> None:
    node, how = resolve_node(model(), UserContext(), None)
    assert (node.id, how) == ("team", "tenant_default")


def test_tenant_root_when_no_default() -> None:
    m = model()
    m.tenant.default_node = None
    node, how = resolve_node(m, UserContext(), None)
    assert (node.id, how) == ("devleaps", "tenant")


@pytest.mark.parametrize(
    "remote",
    [
        "git@github.com:Devleaps/shop.git",
        "git@github.com:Devleaps/shop",
        "https://github.com/Devleaps/shop.git",
        "https://user:token@github.com/Devleaps/shop",
        "ssh://git@github.com/Devleaps/shop.git",
        "ssh://git@github.com:22/Devleaps/shop.git",
        "github.com/Devleaps/shop",
        "  https://github.com/Devleaps/shop/  ",
    ],
)
def test_normalize_remote(remote: str) -> None:
    assert normalize_remote(remote) == "github.com/devleaps/shop"


@pytest.mark.parametrize("remote", [None, "", "not a remote", "/local/path"])
def test_normalize_remote_rejects(remote: str | None) -> None:
    assert normalize_remote(remote) is None


# --- collections: every mode combination -------------------------------------------------------------------


@pytest.mark.parametrize("key", ["standards", "skills", "commands", "agents", "mcp"])
def test_collection_union_with_why(key: str) -> None:
    m = model(tenant={key: {"mode": "extendable", "add": ["a"]}}, team={key: {"mode": "open", "add": ["b"]}})
    p = run(m)
    items = getattr(p, key)
    assert names(items) == ["a", "b"]
    assert whys(items) == {"a": ("devleaps", "extendable"), "b": ("devleaps.opco.team", "open")}
    assert all(i.why.version == V for i in items)


@pytest.mark.parametrize(
    ("parent_mode", "removed"),
    [("open", True), ("extendable", False), ("locked", False)],
)
def test_child_remove_depends_on_parent_mode(parent_mode: str, removed: bool) -> None:
    m = model(tenant={"skills": {"mode": parent_mode, "add": ["a", "b"]}}, team={"skills": {"remove": ["a"]}})
    assert names(run(m).skills) == (["b"] if removed else ["a", "b"])


@pytest.mark.parametrize(("parent_mode", "added"), [("open", True), ("extendable", True), ("locked", False)])
def test_child_add_depends_on_parent_mode(parent_mode: str, added: bool) -> None:
    m = model(tenant={"skills": {"mode": parent_mode, "add": ["a"]}}, team={"skills": {"add": ["b"]}})
    assert names(run(m).skills) == (["a", "b"] if added else ["a"])


def test_lock_in_the_middle_freezes_everything_below() -> None:
    m = model(
        tenant={"standards": {"mode": "open", "add": ["a"]}},
        opco={"standards": {"mode": "locked", "add": ["b"]}},
        team={"standards": {"mode": "open", "add": ["c"], "remove": ["a"]}},
        project={"standards": {"mode": "open", "add": ["d"]}},
    )
    p = run(m, repo=None, user=UserContext())
    assert names(p.standards) == ["a", "b"]


def test_open_item_can_be_removed_then_readded_lower() -> None:
    m = model(
        tenant={"skills": {"mode": "open", "add": ["a"]}},
        opco={"skills": {"mode": "open", "remove": ["a"]}},
        team={"skills": {"mode": "extendable", "add": ["a"]}},
    )
    assert whys(run(m).skills) == {"a": ("devleaps.opco.team", "extendable")}


def test_readding_an_extendable_item_cannot_loosen_it() -> None:
    m = model(
        tenant={"skills": {"mode": "extendable", "add": ["a"]}},
        team={"skills": {"mode": "open", "add": ["a"]}},
    )
    # The tenant's extendable why stays, so a project below still cannot remove it.
    assert whys(run(m).skills) == {"a": ("devleaps", "extendable")}


def test_open_item_readded_moves_its_why_down() -> None:
    m = model(
        tenant={"skills": {"mode": "open", "add": ["a"]}}, team={"skills": {"mode": "locked", "add": ["a"]}}
    )
    assert whys(run(m).skills) == {"a": ("devleaps.opco.team", "locked")}


def test_unknown_items_are_ignored() -> None:
    m = model(tenant={"skills": {"add": ["a", "ghost"]}})
    assert names(run(m).skills) == ["a"]


# --- policies and permissions: tighten-only ----------------------------------------------------------------


def test_policies_can_be_added_below_a_lock_but_not_removed() -> None:
    m = model(
        tenant={"policies": {"mode": "locked", "bundles": ["a"]}},
        team={"policies": {"mode": "open", "add": ["b"], "remove": ["a"]}},
    )
    p = run(m)
    assert names(p.policies.bundles) == ["a", "b"]
    assert {b.name: (b.why.node, b.why.mode) for b in p.policies.bundles} == {
        "a": ("devleaps", "locked"),
        "b": ("devleaps.opco.team", "open"),
    }


def test_permissions_union_and_lock() -> None:
    m = model(
        tenant={"permissions": {"mode": "locked", "deny": ["Bash(rm:*)"]}},
        team={
            "permissions": {"allow": ["Bash(rm -rf:*)"], "ask": ["Bash(git push:*)"], "deny": ["Bash(rm:*)"]}
        },
    )
    perms = run(m).permissions
    assert perms.deny == ["Bash(rm:*)"]
    assert perms.ask == ["Bash(git push:*)"]
    assert perms.allow == []


def test_permissions_allow_when_open() -> None:
    m = model(
        tenant={"permissions": {"mode": "open", "allow": ["Read"]}}, team={"permissions": {"allow": ["Glob"]}}
    )
    assert run(m).permissions.allow == ["Read", "Glob"]


# --- scalars -----------------------------------------------------------------------------------------------


def test_scalar_lowest_open_level_wins() -> None:
    m = model(
        tenant={"sync_interval": {"mode": "open", "value": "30m"}},
        team={"sync_interval": {"mode": "open", "value": "5m"}},
    )
    s = run(m).settings["sync_interval"]
    assert s.value == "5m"
    assert (s.why.node, s.why.mode) == ("devleaps.opco.team", "open")


def test_scalar_lock_stops_overrides() -> None:
    m = model(
        tenant={"default_decision": {"mode": "open", "value": "allow"}},
        opco={"default_decision": {"mode": "locked", "value": "ask"}},
        team={"default_decision": {"mode": "open", "value": "allow"}},
    )
    p = run(m)
    assert p.policies.default_decision == "ask"
    assert p.settings["default_decision"].why.node == "devleaps.opco"


def test_scalar_defaults_carry_a_tenant_why() -> None:
    p = run(model())
    assert p.settings["sync_interval"].value == "15m"
    assert p.settings["sync_interval"].why.node == "devleaps"
    assert p.policies.default_decision == "allow"
    assert p.telemetry.model_dump() == {"enabled": True, "log_prompts": False, "log_tool_details": False}


def test_fail_mode_closed_denies_offline_and_keeps_reads() -> None:
    """TEMPA-294: closed is the signed profile's offline default deny; the read-only tools stay allowed."""
    p = run(model(tenant={"fail_mode": {"mode": "locked", "value": "closed"}}))
    assert p.offline.default_decision == "deny"
    assert {"Read", "Glob", "Grep"} <= set(p.offline.allow_tools)
    assert p.settings["fail_mode"].value == "closed"


@pytest.mark.parametrize("settings", [{}, {"fail_mode": {"mode": "open", "value": "ask"}}])
def test_fail_mode_ask_or_unset_asks_offline(settings: dict[str, Any]) -> None:
    p = run(model(tenant=settings))
    assert p.offline.default_decision == "ask"
    assert p.settings["fail_mode"].value == "ask"


def test_fail_mode_locked_at_the_tenant_holds_below() -> None:
    m = model(
        tenant={"fail_mode": {"mode": "locked", "value": "closed"}},
        team={"fail_mode": {"mode": "open", "value": "ask"}},
    )
    p = run(m)
    assert p.offline.default_decision == "deny"
    assert (p.settings["fail_mode"].why.node, p.settings["fail_mode"].why.mode) == ("devleaps", "locked")


def test_fail_mode_open_at_the_tenant_lets_a_team_choose() -> None:
    m = model(
        tenant={"fail_mode": {"mode": "open", "value": "ask"}},
        team={"fail_mode": {"value": "closed"}},
    )
    assert run(m).offline.default_decision == "deny"


@pytest.mark.parametrize(("value", "offline"), [("closed", "deny"), ("ask", "ask")])
def test_a_kill_switch_keeps_the_fail_mode(value: str, offline: str) -> None:
    """The minimal profile drops the config, but a tenant that fails closed keeps failing closed."""
    stripped = minimal(run(model(tenant={"fail_mode": {"mode": "locked", "value": value}})), "kill-switch:x")
    assert stripped.settings["fail_mode"].value == value
    assert stripped.offline.default_decision == offline
    assert stripped.policies.default_decision == "ask"


def test_fail_mode_takes_ask_or_closed_only() -> None:
    with pytest.raises(ValueError, match="fail_mode must be ask or closed"):
        parse_settings({"fail_mode": {"value": "open"}})


def test_external_mcp_is_on_unless_a_node_blocks_it() -> None:
    assert run(model()).policies.allow_external_mcp is True
    m = model(team={"allow_external_mcp": {"value": False}})
    assert run(m).policies.allow_external_mcp is False


def test_telemetry_opt_in_per_node() -> None:
    m = model(tenant={"log_prompts": {"mode": "open", "value": False}}, team={"log_prompts": {"value": True}})
    assert run(m).telemetry.log_prompts is True


# --- kill list ---------------------------------------------------------------------------------------------


def test_kill_list_removes_items_even_when_locked() -> None:
    m = model(
        tenant={
            "skills": {"mode": "locked", "add": ["a", "b"]},
            "mcp": {"mode": "locked", "add": ["a"]},
            "policies": {"mode": "locked", "add": ["a", "b"]},
        }
    )
    killed = frozenset({KilledAsset("skill", "a"), KilledAsset("mcp", "a"), KilledAsset("bundle", "b")})
    p = run(m, killed=killed)
    assert names(p.skills) == ["b"]
    assert p.mcp == []
    assert names(p.policies.bundles) == ["a"]


# --- whole profile ---------------------------------------------------------------------------------------


def test_profile_metadata() -> None:
    p = run(model(), user=UserContext(id="u-9"), repo="https://github.com/Devleaps/x")
    assert p.version == V
    assert p.issued_at == NOW
    assert p.expires_at == NOW + timedelta(hours=1)
    assert p.node.model_dump() == {"id": "team", "path": "devleaps.opco.team", "kind": "team"}
    assert p.repo == "github.com/devleaps/x"
    assert p.user == "u-9"
    assert p.signature is None
    assert p.offline.default_decision == "ask"
    assert "Read" in p.offline.allow_tools


def test_resolver_is_deterministic() -> None:
    m = model(tenant={"skills": {"add": ["a", "b"]}})
    assert run(m).model_dump() == run(m).model_dump()


def test_fixture_config_end_to_end() -> None:
    cfg, issues = load_and_validate(FIXTURE)
    assert cfg is not None, issues
    platform = resolve(
        cfg, version=V, user=UserContext(id="u1"), repo="git@github.com:Devleaps/shop.git", now=NOW
    )
    assert platform.matched_by == "repo"
    p = platform.profile
    assert p.node.path == "devleaps.opco-nl.dept-delivery.team-platform"
    assert names(p.standards) == ["git-and-pr", "security-basics", "python-fastapi"]
    assert whys(p.standards)["security-basics"] == ("devleaps.opco-nl", "extendable")
    assert names(p.skills) == []  # tdd-workflow is open at the tenant and removed by the team
    assert names(p.policies.bundles) == ["universal", "python_uv"]
    assert p.policies.default_decision == "ask"
    assert names(p.mcp) == ["company-docs"]
    assert p.permissions.deny == ["Bash(terraform apply:*)"]
    assert p.permissions.ask == ["Bash(git push:*)"]
    assert p.settings["sync_interval"].value == "15m"
    assert names(p.commands) == ["review"]
    assert names(p.agents) == ["reviewer"]

    data = resolve(cfg, version=V, user=UserContext(groups=frozenset({"grp-data"})), repo=None, now=NOW)
    assert (data.node.id, data.matched_by) == ("team-data", "default_team")
    assert names(data.profile.skills) == ["tdd-workflow"]
    assert data.profile.settings["sync_interval"].value == "30m"


def test_profile_carries_the_step_model() -> None:
    steps = run(model(project={})).steps
    assert steps is not None
    assert [s.id for s in steps.steps] == ["refine", "design", "develop", "review", "deliver"]
    develop = next(s for s in steps.steps if s.id == "develop")
    assert [(sub.id, sub.label) for sub in develop.sub_steps][:2] == [("build", "Build"), ("test", "Test")]
    assert steps.rules[0].step == "deliver.merged"
