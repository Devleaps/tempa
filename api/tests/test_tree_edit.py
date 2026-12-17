"""Structured tree edits (TEMPA-085): every operation's YAML (golden files), kind order and repo uniqueness,
deletes with children or repos, setting shapes, and that the result is what the validator accepts.

Regenerate the golden files after an intended change of the YAML form with
`TEMPA_UPDATE_GOLDEN=1 uv run pytest tests/test_tree_edit.py`, and review their diff.
"""

import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import TypeAdapter

from tempa_config import load_and_validate
from tempa_config.tree_edit import (
    EditError,
    Operation,
    apply,
    asset_names,
    dump_file,
    node_json,
    normalise_repo,
    read_tree,
)
from tests.conftest import CONFIG_FIXTURE

GOLDEN = Path(__file__).parent / "fixtures" / "tree_edit"
TEAM_PLATFORM = "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
TEAM_DATA = "nodes/opco-nl/team-data/node.yaml"
OPS: TypeAdapter[Any] = TypeAdapter(Operation)


def fixture_files() -> dict[str, bytes]:
    return {
        p.relative_to(CONFIG_FIXTURE).as_posix(): p.read_bytes()
        for p in CONFIG_FIXTURE.rglob("*")
        if p.is_file()
    }


def run(files: dict[str, bytes], *ops: dict[str, Any]) -> tuple[dict[str, bytes], list[str]]:
    result = apply(files, [OPS.validate_python(op) for op in ops])
    return result.files, result.done


def golden(name: str, text: bytes | str) -> None:
    content = text.decode() if isinstance(text, bytes) else text
    path = GOLDEN / name
    if os.environ.get("TEMPA_UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    assert content == path.read_text(), f"{name} differs from its golden file"


def refused(files: dict[str, bytes], *ops: dict[str, Any]) -> EditError:
    with pytest.raises(EditError) as caught:
        run(files, *ops)
    return caught.value


def valid(files: dict[str, bytes], tmp_path: Path) -> list[str]:
    """The validator's errors for the tree (none: an empty list)."""
    for path, data in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _, issues = load_and_validate(tmp_path)
    return [f"{i.file}: {i.message}" for i in issues if i.level == "error"]


# --- reading ----------------------------------------------------------------------------------------------


def test_the_tree_is_read_like_the_loader_reads_it() -> None:
    tree = read_tree(fixture_files())
    assert list(tree.nodes) == [
        "devleaps",
        "opco-nl",
        "dept-delivery",
        "team-platform",
        "team-data",
        "opco-sr",
    ]
    assert tree.nodes["team-platform"].parent == "dept-delivery"
    assert tree.path("team-platform") == ["devleaps", "opco-nl", "dept-delivery", "team-platform"]
    shown = node_json(tree, tree.nodes["team-platform"])
    assert shown["repos"] == ["github.com/Devleaps/shop", "github.com/Devleaps/billing-api"]
    assert shown["groups"][1] == {"id": "grp-platform-leads", "role": "team_lead"}
    # `bundles:` shows as `add:`, the one list the editor edits.
    assert shown["settings"]["policies"] == {"mode": "locked", "add": ["python_uv"]}
    assert node_json(tree, tree.nodes["opco-nl"])["children"] == ["dept-delivery", "team-data"]


def test_a_folder_without_node_yaml_only_groups_and_a_broken_file_hides_its_subtree() -> None:
    files = fixture_files()
    files["nodes/opco-sr/teams/team-x/node.yaml"] = b"kind: team\nid: team-x\n"
    files["nodes/opco-nl/team-data/node.yaml"] = b"kind: [team\n"
    files["nodes/opco-nl/team-data/proj/node.yaml"] = b"kind: project\nid: proj\n"
    tree = read_tree(files)
    assert tree.nodes["team-x"].parent == "opco-sr"
    assert "team-data" not in tree.nodes and "proj" not in tree.nodes
    assert [b[0] for b in tree.broken] == [TEAM_DATA, "nodes/opco-nl/team-data/proj/node.yaml"]
    assert "not valid YAML" in tree.broken[0][1]
    error = refused(files, {"op": "update_node", "node": "team-data", "name": "x"})
    assert error.status == 404 and error.message == "no node 'team-data' in this draft"


# --- add ----------------------------------------------------------------------------------------------------


def test_add_node_writes_a_new_node_yaml(tmp_path: Path) -> None:
    files, done = run(
        fixture_files(),
        {"op": "add_node", "id": "team-web", "kind": "team", "parent": "opco-nl", "name": " Web "},
    )
    golden("add_node.yaml", files["nodes/opco-nl/team-web/node.yaml"])
    assert done == ["added team team-web under opco-nl (nodes/opco-nl/team-web/node.yaml)"]
    files, _ = run(files, {"op": "add_node", "id": "opco-be", "kind": "opco", "parent": "devleaps"})
    assert files["nodes/opco-be/node.yaml"] == b"kind: opco\nid: opco-be\nname: opco-be\n"
    assert valid(files, tmp_path) == []


def test_kind_order_is_refused() -> None:
    files, _ = run(
        fixture_files(), {"op": "add_node", "id": "proj-a", "kind": "project", "parent": "team-platform"}
    )
    error = refused(files, {"op": "add_node", "id": "team-x", "kind": "team", "parent": "proj-a"})
    assert error.status == 422
    assert error.message == (
        "a team cannot sit under a project (proj-a): kinds go tenant → opco → dept → team → project, top down"
    )
    assert (
        refused(files, {"op": "add_node", "id": "opco-x", "kind": "opco", "parent": "opco-nl"}).status == 422
    )
    # A level may be skipped: a project right under an opco is fine.
    run(files, {"op": "add_node", "id": "proj-b", "kind": "project", "parent": "opco-sr"})
    assert refused(files, {"op": "move_node", "node": "dept-delivery", "parent": "team-data"}).status == 422
    assert refused(files, {"op": "move_node", "node": "opco-nl", "parent": "opco-sr"}).status == 422


def test_add_refuses_an_id_or_folder_in_use() -> None:
    error = refused(
        fixture_files(), {"op": "add_node", "id": "team-data", "kind": "team", "parent": "opco-sr"}
    )
    assert error.status == 409 and error.message == f"node id 'team-data' is already used by {TEAM_DATA}"
    files = fixture_files() | {"nodes/opco-sr/team-y/README.md": b"notes\n"}
    error = refused(files, {"op": "add_node", "id": "team-y", "kind": "team", "parent": "opco-sr"})
    assert error.status == 409 and "nodes/opco-sr/team-y/ exists already" in error.message
    assert refused(files, {"op": "add_node", "id": "x", "kind": "team", "parent": "nope"}).status == 404
    with pytest.raises(ValueError):
        OPS.validate_python({"op": "add_node", "id": "Bad Id", "kind": "team", "parent": "opco-nl"})


# --- update -------------------------------------------------------------------------------------------------


def test_update_node_writes_name_repos_and_groups(tmp_path: Path) -> None:
    files, done = run(
        fixture_files(),
        {
            "op": "update_node",
            "node": "team-data",
            "name": "Data & AI",
            "repos": [
                "git@github.com:Devleaps/analytics.git",
                "https://github.com/Devleaps/Data-Warehouse/",
                "github.com/Devleaps/analytics",
            ],
            "groups": [
                {"id": "grp-data", "role": "developer", "default": True},
                {"id": "11111111-2222-3333-4444-555555555555", "role": "team_lead"},
            ],
        },
    )
    golden("update_node.yaml", files[TEAM_DATA])
    assert done == ["changed name, repos, groups of team-data"]
    assert valid(files, tmp_path) == []
    # Empty lists drop the key; the tenant has no repos.
    files, _ = run(files, {"op": "update_node", "node": "team-data", "repos": [], "groups": []})
    assert files[TEAM_DATA] == b"kind: team\nid: team-data\nname: Data & AI\n"
    assert (
        refused(files, {"op": "update_node", "node": "devleaps", "repos": ["github.com/a/b"]}).status == 422
    )
    assert refused(files, {"op": "update_node", "node": "team-data"}).status == 422
    assert refused(files, {"op": "update_node", "node": "team-data", "name": "  "}).status == 422


def test_a_repo_belongs_to_one_node() -> None:
    error = refused(
        fixture_files(),
        {"op": "update_node", "node": "team-data", "repos": ["https://github.com/devleaps/SHOP.git"]},
    )
    assert error.status == 409
    assert (
        error.message
        == "repo github.com/devleaps/SHOP already belongs to node 'team-platform': a repo has one node"
    )
    error = refused(fixture_files(), {"op": "update_node", "node": "team-data", "repos": ["not a repo"]})
    assert error.status == 422 and "is not a repo like github.com/org/name" in error.message


@pytest.mark.parametrize(
    ("remote", "repo"),
    [
        ("git@github.com:Devleaps/shop.git", "github.com/Devleaps/shop"),
        ("https://GitHub.com/Devleaps/shop", "github.com/Devleaps/shop"),
        ("ssh://git@github.com:22/Devleaps/shop.git", "github.com/Devleaps/shop"),
        ("https://x-token@gitlab.example.com/acme/api/", "gitlab.example.com/acme/api"),
        (" github.com/Devleaps/shop ", "github.com/Devleaps/shop"),
    ],
)
def test_repos_are_normalised(remote: str, repo: str) -> None:
    assert normalise_repo(remote) == repo


def test_group_bindings_are_checked() -> None:
    twice = [{"id": "g", "role": "developer"}, {"id": "g", "role": "developer", "default": True}]
    error = refused(fixture_files(), {"op": "update_node", "node": "team-data", "groups": twice})
    assert error.status == 422 and error.message == "group g is bound to developer twice"
    with pytest.raises(ValueError):
        OPS.validate_python({"op": "update_node", "node": "x", "groups": [{"id": "g", "role": "boss"}]})


# --- move and delete ----------------------------------------------------------------------------------------


def test_move_node_moves_its_folder_with_its_subtree(tmp_path: Path) -> None:
    before = fixture_files()
    files, done = run(before, {"op": "move_node", "node": "dept-delivery", "parent": "opco-sr"})
    moved = "nodes/opco-sr/dept-delivery/team-platform/node.yaml"
    assert files[moved] == before[TEAM_PLATFORM]  # moved as they are, not rewritten
    assert files["nodes/opco-sr/dept-delivery/node.yaml"] == before["nodes/opco-nl/dept-delivery/node.yaml"]
    assert not any(p.startswith("nodes/opco-nl/dept-delivery/") for p in files)
    assert done == ["moved dept-delivery under opco-sr (nodes/opco-sr/dept-delivery/)"]
    assert read_tree(files).nodes["team-platform"].parent == "dept-delivery"
    assert valid(files, tmp_path) == []
    # Where each file came from, so the draft keeps their modes.
    result = apply(
        before, [OPS.validate_python({"op": "move_node", "node": "dept-delivery", "parent": "opco-sr"})]
    )
    assert result.moved[moved] == TEAM_PLATFORM
    assert refused(before, {"op": "move_node", "node": "opco-nl", "parent": "team-platform"}).status == 422
    assert refused(before, {"op": "move_node", "node": "devleaps", "parent": "opco-nl"}).status == 422
    same, done = run(before, {"op": "move_node", "node": "team-data", "parent": "opco-nl"})
    assert same == before and done == ["team-data is under opco-nl already"]


def test_delete_refuses_children_and_repos_unless_forced() -> None:
    files = fixture_files()
    error = refused(files, {"op": "delete_node", "node": "opco-nl"})
    assert error.status == 409
    assert error.message.startswith("opco-nl has 2 child node(s) and 0 repo(s): move or delete those first")
    assert refused(files, {"op": "delete_node", "node": "team-data"}).message.startswith(
        "team-data has 0 child node(s) and 1 repo(s)"
    )
    # team-platform is the tenant's default_node: deleting it (or its opco) would break the config.
    error = refused(files, {"op": "delete_node", "node": "dept-delivery", "force": True})
    assert error.message == "team-platform is the tenant's default_node: choose another default first"
    files, done = run(files, {"op": "delete_node", "node": "team-data", "force": True})
    assert TEAM_DATA not in files and done == ["deleted team-data"]
    files, done = run(files, {"op": "delete_node", "node": "opco-sr"})
    assert "nodes/opco-sr/node.yaml" not in files and done == ["deleted opco-sr"]
    assert refused(files, {"op": "delete_node", "node": "devleaps", "force": True}).status == 422


# --- settings -----------------------------------------------------------------------------------------------


def test_set_setting_writes_each_shape(tmp_path: Path) -> None:
    files, done = run(
        fixture_files(),
        {
            "op": "set_setting",
            "node": "team-platform",
            "key": "standards",
            "mode": "open",
            "add": ["python-fastapi", "git-and-pr", "python-fastapi"],
        },
        {
            "op": "set_setting",
            "node": "team-platform",
            "key": "permissions",
            "deny": ["Bash(rm -rf:*)"],
            "ask": ["Bash(git push:*)"],
        },
        {
            "op": "set_setting",
            "node": "team-platform",
            "key": "default_decision",
            "mode": "locked",
            "value": "deny",
        },
        {"op": "set_setting", "node": "team-platform", "key": "sync_interval", "unset": True},
        {
            "op": "set_setting",
            "node": "team-platform",
            "key": "work_references",
            "value": [
                {
                    "tracker": "github",
                    "pattern": "TEMPA-(\\d+)",
                    "url": "https://github.com/Devleaps/tempa/issues?q=TEMPA-{key}",
                },
                {"tracker": "atlas", "pattern": "https://atlas\\.devleaps\\.nl/doc/[\\w-]+"},
            ],
        },
    )
    golden("set_setting.yaml", files[TEAM_PLATFORM])
    assert done == [
        "set standards on team-platform (open)",
        "set permissions on team-platform (extendable)",
        "set default_decision on team-platform (locked)",
        "removed sync_interval from team-platform",
        "set work_references on team-platform (open)",
    ]
    # default_decision is locked at the tenant: the op writes it, the validator says it is not allowed.
    assert valid(files, tmp_path) == [
        f"{TEAM_PLATFORM}: default_decision is locked at 'devleaps'; 'team-platform' cannot change it"
    ]


def test_set_setting_on_the_tenant_rewrites_tenant_yaml_in_the_fixed_form(tmp_path: Path) -> None:
    files, _ = run(
        fixture_files(),
        {
            "op": "set_setting",
            "node": "devleaps",
            "key": "work_board",
            "mode": "locked",
            "value": {"visibility": "team"},
        },
        {
            "op": "update_node",
            "node": "devleaps",
            "groups": [{"id": "grp-platform-owners", "role": "platform_owner"}],
        },
    )
    golden("tenant.yaml", files["tenant.yaml"])
    assert valid(files, tmp_path) == []


@pytest.mark.parametrize(
    ("op", "status", "message"),
    [
        ({"key": "nope", "value": 1}, 422, "unknown setting 'nope' (known: standards, skills,"),
        (
            {"key": "standards", "value": ["a"]},
            422,
            "standards is a list setting: it takes add and remove, not value",
        ),
        ({"key": "telemetry", "add": ["a"]}, 422, "telemetry is a value setting: it takes value, not add"),
        (
            {"key": "permissions", "add": ["a"]},
            422,
            "permissions is a object setting: it takes allow and ask and deny",
        ),
        (
            {"key": "telemetry", "mode": "extendable", "value": True},
            422,
            "telemetry takes mode locked or open, not extendable",
        ),
        ({"key": "telemetry"}, 422, "telemetry needs a value"),
        ({"key": "telemetry", "value": "yes"}, 422, "settings.telemetry: telemetry must be true or false"),
        ({"key": "sync_interval", "value": "soon"}, 422, "settings.sync_interval: 'soon' is not a duration"),
        ({"key": "skills", "add": ["Not A Name"]}, 422, "settings.skills: String should match pattern"),
        (
            {"key": "work_board", "value": {"visibility": "named"}},
            422,
            "settings.work_board: work_board.visibility named needs approved_ref",
        ),
    ],
)
def test_set_setting_refuses_what_does_not_fit_the_shape(
    op: dict[str, Any], status: int, message: str
) -> None:
    error = refused(fixture_files(), {"op": "set_setting", "node": "team-data"} | op)
    assert error.status == status
    assert error.message.startswith(message), error.message


def test_a_failed_operation_applies_nothing_and_names_itself() -> None:
    files = fixture_files()
    error = refused(
        files,
        {"op": "add_node", "id": "team-web", "kind": "team", "parent": "opco-nl"},
        {"op": "add_node", "id": "team-web", "kind": "team", "parent": "opco-sr"},
    )
    assert error.message.startswith("operation 2 (add_node): node id 'team-web' is already used by")
    assert files == fixture_files()


# --- the YAML form ------------------------------------------------------------------------------------------


def test_the_yaml_form_is_deterministic_and_round_trips() -> None:
    data = yaml.safe_load(fixture_files()[TEAM_PLATFORM])
    once = dump_file(data, tenant=False)
    assert dump_file(yaml.safe_load(once), tenant=False) == once
    assert yaml.safe_load(once) == data
    # Key order is fixed whatever order the file had; unknown keys keep theirs, after the known ones.
    shuffled = {
        "settings": data["settings"],
        "zzz": 1,
        "name": "Platform",
        "id": "team-platform",
        "kind": "team",
    }
    assert dump_file(shuffled, tenant=False).startswith("kind: team\nid: team-platform\nname: Platform\n")
    assert dump_file(shuffled, tenant=False).endswith("zzz: 1\n")


def test_a_long_setting_is_written_as_a_block() -> None:
    names = [f"standard-number-{i}" for i in range(8)]
    text = dump_file(
        {"kind": "team", "id": "t", "settings": {"standards": {"mode": "open", "add": names}}}, tenant=False
    )
    assert "  standards:\n    mode: open\n    add:\n      - standard-number-0\n" in text
    assert yaml.safe_load(text)["settings"]["standards"]["add"] == names


def test_untouched_files_stay_byte_for_byte() -> None:
    before = fixture_files()
    after, _ = run(before, {"op": "update_node", "node": "team-data", "name": "Data"})
    assert {p for p in before if before[p] != after.get(p)} == {TEAM_DATA}


# --- library packs (TEMPA-118) ------------------------------------------------------------------------------

LOCK = (
    b"pack: web-basics\nversion: 1.0.0\npublisher: devleaps\nbundle: sha256:"
    + b"0" * 64
    + b"\nnode: team-data\nfiles: {}\n"
)


def test_a_node_a_pack_is_subscribed_on_is_not_deleted() -> None:
    files = fixture_files() | {"packs/web-basics/pack.lock": LOCK}
    error = refused(files, {"op": "delete_node", "node": "team-data", "force": True})
    assert error.status == 409
    assert error.message == (
        "library pack web-basics is subscribed on team-data: unsubscribe it (or move the node) first"
    )
    run(files, {"op": "move_node", "node": "team-data", "parent": "opco-sr"})  # the id stays: fine


def test_pack_assets_are_offered_and_packs_are_never_written() -> None:
    files = fixture_files() | {
        "packs/web-basics/pack.lock": LOCK,
        "packs/web-basics/standards/web-style.md": b"# Web\n",
        "packs/web-basics/skills/ui-review/SKILL.md": b"---\nname: ui-review\n---\n",
    }
    names = asset_names(files)
    assert "web-style" in names["standard"] and "ui-review" in names["skill"]
    after, _ = run(
        files,
        {"op": "set_setting", "node": "team-data", "key": "standards", "add": ["web-style"]},
        {"op": "move_node", "node": "team-data", "parent": "opco-sr"},
    )
    packs = {p: d for p, d in files.items() if p.startswith("packs/")}
    assert {p: d for p, d in after.items() if p.startswith("packs/")} == packs


def test_the_yaml_form_survives_a_subscription_rewriting_the_settings() -> None:
    """TEMPA-118's subscribe rewrites a node's settings block line by line: what the editor writes, also a
    setting long enough to be a block, must come through it whole, and the editor reads what it wrote."""
    from tempa_api.services.subscriptions import replace_settings, settings_of

    names = [f"standard-number-{i}" for i in range(8)]
    data: dict[str, Any] = {
        "kind": "team",
        "id": "t",
        "name": "T",
        "groups": [{"id": "g", "role": "developer"}],
        "settings": {
            "standards": {"mode": "open", "add": names},
            "telemetry": {"mode": "open", "value": False},
        },
    }
    text = dump_file(data, tenant=False)
    settings = settings_of(text)
    assert settings == data["settings"]
    settings["skills"] = {"mode": "extendable", "add": ["ui-review"]}
    rewritten = replace_settings(text, settings)
    assert yaml.safe_load(rewritten) == data | {"settings": settings}
    assert yaml.safe_load(dump_file(yaml.safe_load(rewritten), tenant=False)) == yaml.safe_load(rewritten)
