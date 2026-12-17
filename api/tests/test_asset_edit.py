"""Structured asset edits (TEMPA-086): each kind's create, rename and delete (golden files), the frontmatter
round trip, renames updating the nodes' settings, delete refusals, library packs read-only, the MCP endpoint's
schema, and that what the operations write is what the validator accepts.

Regenerate the golden files after an intended change of the form with
`TEMPA_UPDATE_GOLDEN=1 uv run pytest tests/test_asset_edit.py`, and review their diff.
"""

import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import TypeAdapter

from tempa_config.asset_edit import (
    KINDS,
    LABEL,
    AssetOperation,
    McpEndpoint,
    apply,
    get_asset,
    join_markdown,
    list_assets,
    split_markdown,
)
from tempa_config.model import McpFile
from tempa_config.tree_edit import EditError
from tests.test_tree_edit import TEAM_PLATFORM, fixture_files, valid

OPS: TypeAdapter[Any] = TypeAdapter(AssetOperation)
TENANT = "tenant.yaml"
GOLDEN = Path(__file__).parent / "fixtures" / "asset_edit"


def golden(name: str, data: bytes) -> None:
    path = GOLDEN / name
    if os.environ.get("TEMPA_UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert data.decode() == path.read_text(), f"{name} differs from its golden file"


def run(files: dict[str, bytes], *ops: dict[str, Any]) -> tuple[dict[str, bytes], list[str]]:
    result = apply(files, [OPS.validate_python(op) for op in ops])
    return result.files, result.done


def refused(files: dict[str, bytes], *ops: dict[str, Any]) -> EditError:
    with pytest.raises(EditError) as caught:
        run(files, *ops)
    return caught.value


def settings_of(files: dict[str, bytes], path: str) -> dict[str, Any]:
    data = yaml.safe_load(files[path])
    settings: dict[str, Any] = data.get("settings") or {}
    return settings


# --- create -------------------------------------------------------------------------------------------------


def test_create_each_kind_in_its_layout(tmp_path: Path) -> None:
    files, done = run(
        fixture_files(),
        {
            "op": "put_asset",
            "kind": "standard",
            "name": "nextjs",
            "create": True,
            "frontmatter": {"description": "Next.js: App Router, server components"},
            "body": "# Next.js\n\n- Server components by default.\n",
        },
        {
            "op": "put_asset",
            "kind": "skill",
            "name": "release-notes",
            "create": True,
            "frontmatter": {"description": "Write release notes from merged pull requests", "license": "MIT"},
            "body": "# Release notes\n\nRead template.md first.\n",
            "files": {"template.md": "## Changes\n", "scripts/collect.sh": "#!/bin/sh\ngh pr list\n"},
        },
        {
            "op": "put_asset",
            "kind": "command",
            "name": "ship",
            "create": True,
            "frontmatter": {"description": "Open a pull request", "argument-hint": "[title]"},
            "body": "Open a pull request for the current branch.\n",
        },
        {
            "op": "put_asset",
            "kind": "agent",
            "name": "security-reviewer",
            "create": True,
            "frontmatter": {"description": "Reviews a diff for security problems: injection, secrets, auth"},
            "body": "You review diffs for security problems.\n",
        },
        {
            "op": "put_asset",
            "kind": "mcp",
            "name": "atlas",
            "create": True,
            "endpoint": {
                "url": "https://atlas.example.com/mcp",
                "auth": "none",
                "tools": ["search", "fetch", "search"],
                "description": "Company knowledge",
            },
        },
    )
    assert done == [
        "added standard nextjs (standards/nextjs.md)",
        "added skill release-notes (skills/release-notes/SKILL.md); added template.md, "
        "added scripts/collect.sh",
        "added command ship (commands/ship.md)",
        "added subagent security-reviewer (agents/security-reviewer.md)",
        "added MCP endpoint atlas (mcp/atlas.yaml)",
    ]
    for path, name in [
        ("standards/nextjs.md", "standard.md"),
        ("skills/release-notes/SKILL.md", "skill.md"),
        ("commands/ship.md", "command.md"),
        ("agents/security-reviewer.md", "agent.md"),
        ("mcp/atlas.yaml", "mcp.yaml"),
    ]:
        golden(name, files[path])
    assert files["skills/release-notes/scripts/collect.sh"] == b"#!/bin/sh\ngh pr list\n"
    assert valid(files, tmp_path) == []


def test_create_refuses_a_name_in_use_or_a_bad_name() -> None:
    files = fixture_files()
    error = refused(files, {"op": "put_asset", "kind": "standard", "name": "git-and-pr", "create": True})
    assert (
        error.status == 409
        and error.message == "standard git-and-pr exists already (standards/git-and-pr.md)"
    )
    error = refused(files, {"op": "put_asset", "kind": "standard", "name": "Git_PR", "body": "x"})
    assert error.status == 422 and error.message.startswith("'Git_PR' is not a valid standard name")
    error = refused(files, {"op": "put_asset", "kind": "skill", "name": "x", "body": "no description\n"})
    assert error.status == 422 and error.message.startswith("a skill needs a description in its frontmatter")
    error = refused(
        files, {"op": "put_asset", "kind": "agent", "name": "x", "frontmatter": {"description": ""}}
    )
    assert error.status == 422 and error.message.startswith("a subagent needs a description")
    error = refused(
        files,
        {"op": "put_asset", "kind": "skill", "name": "x", "frontmatter": {"name": "y", "description": "d"}},
    )
    assert error.message == "the frontmatter name of skill x must be 'x': rename the skill instead"


@pytest.mark.parametrize(
    ("op", "message"),
    [
        ({"kind": "mcp", "name": "m", "body": "x"}, "an MCP endpoint takes endpoint"),
        ({"kind": "mcp", "name": "m"}, "an MCP endpoint needs endpoint"),
        ({"kind": "standard", "name": "s", "endpoint": {"url": "https://x.example"}}, "a standard takes"),
        ({"kind": "command", "name": "c", "files": {"a.md": "a"}}, "only a skill has files"),
        ({"kind": "standard", "name": "git-and-pr"}, "put_asset of standard git-and-pr needs something"),
        (
            {"kind": "skill", "name": "tdd-workflow", "files": {"../x.md": "a"}},
            "'../x.md' is not a relative path in the skill's folder",
        ),
        (
            {"kind": "skill", "name": "tdd-workflow", "files": {"SKILL.md": "a"}},
            "SKILL.md is the skill itself",
        ),
    ],
)
def test_put_refuses_fields_the_kind_does_not_take(op: dict[str, Any], message: str) -> None:
    error = refused(fixture_files(), {"op": "put_asset"} | op)
    assert error.status == 422 and error.message.startswith(message), error.message


# --- MCP endpoints ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("endpoint", "message"),
    [
        ({"url": "ftp://x.example/mcp"}, "endpoint.url: String should match pattern"),
        ({"url": "https://x.example", "auth": "basic"}, None),
        ({"url": "https://x.example", "tools": [""]}, None),
    ],
)
def test_the_mcp_endpoint_schema_is_checked(endpoint: dict[str, Any], message: str | None) -> None:
    op = {"op": "put_asset", "kind": "mcp", "name": "m", "endpoint": endpoint}
    if message is None:
        with pytest.raises(ValueError):
            OPS.validate_python(op)  # the form's own schema refuses it
        return
    error = refused(fixture_files(), op)
    assert error.status == 422 and error.message.startswith(message)


def test_the_endpoint_form_is_the_registration_without_its_name() -> None:
    assert set(McpEndpoint.model_fields) == set(McpFile.model_fields) - {"name"}


def test_an_endpoint_round_trips_in_its_form() -> None:
    files = fixture_files()
    asset = get_asset(files, "mcp", "company-docs")
    assert asset["endpoint"] == {
        "url": "https://mcp.orq.ai/v1/devleaps/company-docs",
        "auth": "tempa-device",
        "tools": ["search", "fetch"],
        "description": "The company's documents through an MCP gateway",
    }
    after, done = run(
        files, {"op": "put_asset", "kind": "mcp", "name": "company-docs", "endpoint": asset["endpoint"]}
    )
    assert after == files and done == ["MCP endpoint company-docs is unchanged"]
    after, _ = run(
        files,
        {
            "op": "put_asset",
            "kind": "mcp",
            "name": "company-docs",
            "endpoint": asset["endpoint"] | {"tools": None},
        },
    )
    assert b"tools" not in after["mcp/company-docs.yaml"]


# --- frontmatter --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "---\nname: reviewer\ndescription: x\n---\n\nbody\n",
        "---\n# kept comment\ndescription:   spaced\n---\nno gap\n",
        "---\ndescription: x\n---\n\n\n\nthree blank lines\nno trailing newline",
        "no frontmatter at all\n",
        "",
    ],
)
def test_split_and_join_give_the_file_back(text: str) -> None:
    parts = split_markdown(text)
    assert join_markdown(parts.head, parts.gap, parts.body) == text


def test_the_body_is_written_as_given_and_unchanged_frontmatter_keeps_its_text() -> None:
    files = fixture_files() | {
        "commands/review.md": b"---\n# why: the team asked\ndescription:   Review the diff\n---\n\nOld body\n"
    }
    asset = get_asset(files, "command", "review")
    assert asset["frontmatter"] == {"description": "Review the diff"} and asset["body"] == "Old body\n"
    body = "  New body with *markdown*\n\n\n  and odd spacing  \n"
    after, done = run(
        files,
        {
            "op": "put_asset",
            "kind": "command",
            "name": "review",
            "frontmatter": asset["frontmatter"],
            "body": body,
        },
    )
    assert done == ["changed command review (commands/review.md)"]
    assert after["commands/review.md"].decode() == (
        "---\n# why: the team asked\ndescription:   Review the diff\n---\n\n" + body
    )
    # Changed fields are written by PyYAML, name and description first; the body stays byte for byte.
    after, _ = run(
        after,
        {
            "op": "put_asset",
            "kind": "command",
            "name": "review",
            "frontmatter": {"argument-hint": "[path]", "description": "Review: the diff"},
        },
    )
    assert after["commands/review.md"].decode() == (
        "---\ndescription: 'Review: the diff'\nargument-hint: '[path]'\n---\n\n" + body
    )
    # No fields: no frontmatter.
    after, _ = run(after, {"op": "put_asset", "kind": "command", "name": "review", "frontmatter": {}})
    assert after["commands/review.md"].decode() == body


def test_a_frontmatter_that_does_not_parse_is_replaced_only_on_purpose() -> None:
    files = fixture_files() | {"standards/broken.md": b"---\ndescription: [x\n---\nBody\n"}
    asset = get_asset(files, "standard", "broken")
    assert asset["frontmatter"] is None and "not valid YAML" in asset["error"]
    error = refused(files, {"op": "put_asset", "kind": "standard", "name": "broken", "body": "New\n"})
    assert error.status == 409 and "send all its frontmatter fields to replace it" in error.message
    after, _ = run(
        files,
        {"op": "put_asset", "kind": "standard", "name": "broken", "frontmatter": {"description": "x"}},
    )
    assert after["standards/broken.md"] == b"---\ndescription: x\n---\nBody\n"
    unclosed = fixture_files() | {"standards/open.md": b"---\ndescription: x\nBody\n"}
    error = refused(unclosed, {"op": "put_asset", "kind": "standard", "name": "open", "body": "y"})
    assert error.status == 409 and "not closed with ---" in error.message


# --- skill files --------------------------------------------------------------------------------------------


def test_skill_files_are_added_changed_and_removed(tmp_path: Path) -> None:
    files, done = run(
        fixture_files(),
        {
            "op": "put_asset",
            "kind": "skill",
            "name": "tdd-workflow",
            "files": {"checklist.md": None, "reference/red-green.md": "# Red, green\n"},
        },
    )
    assert done == [
        "changed skill tdd-workflow (skills/tdd-workflow/SKILL.md); removed checklist.md, "
        "added reference/red-green.md"
    ]
    assert "skills/tdd-workflow/checklist.md" not in files
    assert get_asset(files, "skill", "tdd-workflow")["files"] == [
        {"path": "reference/red-green.md", "size": 13, "content": "# Red, green\n"}
    ]
    assert valid(files, tmp_path) == []
    error = refused(
        files, {"op": "put_asset", "kind": "skill", "name": "tdd-workflow", "files": {"x.md": None}}
    )
    assert error.status == 404 and error.message == "skill tdd-workflow has no file x.md"


# --- rename -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "old", "new", "moved", "node_file", "setting"),
    [
        ("standard", "git-and-pr", "git-flow", "standards/git-flow.md", TENANT, "standards"),
        ("skill", "tdd-workflow", "test-first", "skills/test-first/SKILL.md", TEAM_PLATFORM, "skills"),
        ("command", "review", "review-diff", "commands/review-diff.md", TEAM_PLATFORM, "commands"),
        ("agent", "reviewer", "code-reviewer", "agents/code-reviewer.md", TEAM_PLATFORM, "agents"),
        ("mcp", "company-docs", "atlas", "mcp/atlas.yaml", TENANT, "mcp"),
    ],
)
def test_rename_moves_the_asset_and_updates_every_reference(
    tmp_path: Path, kind: str, old: str, new: str, moved: str, node_file: str, setting: str
) -> None:
    files, done = run(fixture_files(), {"op": "rename_asset", "kind": kind, "name": old, "to": new})
    assert moved in files and done[0].startswith(f"renamed {LABEL[kind]} {old} to {new} ({moved})")
    listed = settings_of(files, node_file)[setting]
    items = (listed.get("add") or []) + (listed.get("remove") or [])
    assert new in items and old not in items
    golden(f"rename-{kind}{Path(moved).suffix}", files[moved])
    assert valid(files, tmp_path) == []


def test_rename_updates_add_and_remove_in_one_change() -> None:
    files, done = run(
        fixture_files(), {"op": "rename_asset", "kind": "skill", "name": "tdd-workflow", "to": "tdd"}
    )
    assert done == [
        "renamed skill tdd-workflow to tdd (skills/tdd/SKILL.md); "
        "updated the settings of devleaps, team-platform"
    ]
    assert settings_of(files, TENANT)["skills"] == {"mode": "open", "add": ["tdd"]}
    assert settings_of(files, TEAM_PLATFORM)["skills"] == {"mode": "extendable", "remove": ["tdd"]}
    assert "skills/tdd/checklist.md" in files and not any(p.startswith("skills/tdd-workflow/") for p in files)
    assert files["skills/tdd/SKILL.md"].decode().startswith("---\nname: tdd\n")
    # Untouched node files stay byte for byte.
    assert files["nodes/opco-nl/node.yaml"] == fixture_files()["nodes/opco-nl/node.yaml"]


def test_rename_refusals() -> None:
    files = fixture_files()
    error = refused(
        files, {"op": "rename_asset", "kind": "standard", "name": "git-and-pr", "to": "python-fastapi"}
    )
    assert error.status == 409 and error.message.startswith("standard python-fastapi exists already")
    error = refused(files, {"op": "rename_asset", "kind": "standard", "name": "nope", "to": "x"})
    assert error.status == 404 and error.message == "no standard 'nope' in this draft"
    error = refused(files, {"op": "rename_asset", "kind": "standard", "name": "git-and-pr", "to": "Bad"})
    assert error.status == 422
    same, done = run(
        files, {"op": "rename_asset", "kind": "standard", "name": "git-and-pr", "to": "git-and-pr"}
    )
    assert same == files and done == ["standard git-and-pr is named git-and-pr already"]
    broken = files | {"nodes/opco-sr/node.yaml": b"kind: [opco\n"}
    error = refused(broken, {"op": "rename_asset", "kind": "standard", "name": "git-and-pr", "to": "git"})
    assert error.status == 409 and error.message.startswith("nodes/opco-sr/node.yaml does not load")


def test_an_mcp_rename_says_what_goes_by_name() -> None:
    _, done = run(
        fixture_files(), {"op": "rename_asset", "kind": "mcp", "name": "company-docs", "to": "atlas"}
    )
    assert "mcp_credential:company-docs" in done[0] and "mcp_urls" in done[0]


# --- delete -------------------------------------------------------------------------------------------------


def test_delete_refuses_a_referenced_asset_unless_forced(tmp_path: Path) -> None:
    files = fixture_files()
    error = refused(files, {"op": "delete_asset", "kind": "skill", "name": "tdd-workflow"})
    assert error.status == 409
    assert error.message == (
        "skill tdd-workflow is used by devleaps (add), team-platform (remove): take it out of those settings "
        "first, or delete it with force (the references go too)"
    )
    after, done = run(files, {"op": "delete_asset", "kind": "skill", "name": "tdd-workflow", "force": True})
    assert done == [
        "deleted skill tdd-workflow (2 files); took it out of the settings of devleaps, team-platform"
    ]
    assert not any(p.startswith("skills/") for p in after)
    assert settings_of(after, TENANT)["skills"] == {"mode": "open"}
    assert settings_of(after, TEAM_PLATFORM)["skills"] == {"mode": "extendable"}
    assert valid(after, tmp_path) == []


def test_an_unused_asset_is_deleted() -> None:
    files = fixture_files() | {"standards/old.md": b"# Old\n"}
    after, done = run(files, {"op": "delete_asset", "kind": "standard", "name": "old"})
    assert done == ["deleted standard old"] and after == fixture_files()


# --- library packs (TEMPA-118) ------------------------------------------------------------------------------

PACK = {
    "packs/web-basics/standards/web-style.md": b"---\ndescription: Web\n---\n# Web\n",
    "packs/web-basics/skills/ui-review/SKILL.md": b"---\nname: ui-review\ndescription: d\n---\n",
}


@pytest.mark.parametrize(
    "op",
    [
        {"op": "put_asset", "kind": "standard", "name": "web-style", "body": "x"},
        {"op": "rename_asset", "kind": "standard", "name": "web-style", "to": "x"},
        {"op": "delete_asset", "kind": "skill", "name": "ui-review", "force": True},
    ],
)
def test_pack_assets_are_read_only(op: dict[str, Any]) -> None:
    files = fixture_files() | PACK
    error = refused(files, op)
    assert error.status == 422 and error.action == "subscription"
    assert "comes from library pack web-basics" in error.message


def test_a_pack_name_is_taken() -> None:
    files = fixture_files() | PACK
    error = refused(files, {"op": "put_asset", "kind": "standard", "name": "web-style", "create": True})
    assert error.status == 409 and error.message.startswith("library pack web-basics has a standard named")
    error = refused(
        files, {"op": "rename_asset", "kind": "standard", "name": "git-and-pr", "to": "web-style"}
    )
    assert error.status == 409


# --- listing ------------------------------------------------------------------------------------------------


def test_the_list_says_who_uses_what() -> None:
    listed = list_assets(fixture_files() | PACK)
    assert listed["references"] is True
    by = {(a["kind"], a["name"]): a for a in listed["assets"]}
    assert [k for k, _ in by] == sorted((k for k, _ in by), key=KINDS.index)
    skill = by[("skill", "tdd-workflow")]
    assert skill["used_by"] == [
        {"node": "devleaps", "list": "add"},
        {"node": "team-platform", "list": "remove"},
    ]
    assert (
        skill["files"] == [{"path": "checklist.md", "size": 37}] and skill["folder"] == "skills/tdd-workflow"
    )
    assert (
        by[("agent", "reviewer")]["description"] == "Reviews code changes for correctness and our standards"
    )
    pack = by[("standard", "web-style")]
    assert pack["pack"] == "web-basics" and pack["read_only"] is True
    assert pack["path"] == "packs/web-basics/standards/web-style.md"
    assert get_asset(fixture_files() | PACK, "standard", "web-style")["read_only"] is True
    assert list_assets(fixture_files() | {TENANT: b"id: [x\n"})["references"] is False
    with pytest.raises(EditError):
        get_asset(fixture_files(), "standard", "nope")
