"""Structured policy bundle edits (TEMPA-087): create (golden starter files), rule, test and sample files,
rename and delete keeping the nodes' `policies` settings (`add`, `bundles`, `remove`) right, library pack
bundles read-only, the samples.yaml format, and that what the operations write is what the validator accepts
(with OPA's checks when an `opa` binary is there).

Regenerate the golden files after an intended change with
`TEMPA_UPDATE_GOLDEN=1 uv run pytest tests/test_policy_edit.py`, and review their diff.
"""

import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import TypeAdapter

from tempa_api.tool_kinds import TOOL_KINDS
from tempa_config import load_and_validate, opa, samples
from tempa_config.policy_edit import (
    PolicyOperation,
    apply,
    bundle_modules,
    get_file,
    list_bundles,
    renamed_source,
    unit_test_files,
)
from tempa_config.tree_edit import EditError
from tempa_config.wasm import opa_binary
from tests.test_tree_edit import TEAM_PLATFORM, fixture_files, valid

OPS: TypeAdapter[Any] = TypeAdapter(PolicyOperation)
TENANT = "tenant.yaml"
GOLDEN = Path(__file__).parent / "fixtures" / "policy_edit"
needs_opa = pytest.mark.skipif(opa_binary() is None, reason="no opa binary")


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


def policies_of(files: dict[str, bytes], path: str) -> Any:
    return (yaml.safe_load(files[path]).get("settings") or {}).get("policies")


def issues(files: dict[str, bytes], tmp_path: Path) -> list[str]:
    for path, data in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _, found = load_and_validate(tmp_path)
    return [f"{i.level} {i.file}:{i.line}: {i.message}" for i in found]


# --- create and files ---------------------------------------------------------------------------------------


def test_create_a_bundle_with_a_starter_rule(tmp_path: Path) -> None:
    files, done = run(fixture_files(), {"op": "create_bundle", "name": "deploys"})
    assert done == ["added policy bundle deploys (policies/deploys/deploys.rego)"]
    golden("starter.rego", files["policies/deploys/deploys.rego"])
    assert valid(files, tmp_path) == []


def test_starter_tests_and_samples(tmp_path: Path) -> None:
    files, done = run(
        fixture_files(),
        {"op": "create_bundle", "name": "deploys"},
        {"op": "put_policy_file", "bundle": "deploys", "file": "deploys_test.rego", "create": True},
        {"op": "put_policy_file", "bundle": "deploys", "file": "samples.yaml", "create": True},
    )
    assert done[1:] == ["added policies/deploys/deploys_test.rego", "added policies/deploys/samples.yaml"]
    golden("starter_test.rego", files["policies/deploys/deploys_test.rego"])
    golden("starter_samples.yaml", files["policies/deploys/samples.yaml"])
    assert [i for i in issues(files, tmp_path) if i.startswith("error")] == []
    assert unit_test_files(files) == ["policies/deploys/deploys_test.rego"]
    assert set(bundle_modules(files, "deploys")) == {
        "policies/deploys/deploys.rego",
        "policies/deploys/deploys_test.rego",
        "policies/helpers/flags.rego",
        "policies/python_uv/uv.rego",
        "policies/universal/git.rego",
    }


@needs_opa
def test_the_starters_pass_opa(tmp_path: Path) -> None:
    files, _ = run(
        fixture_files(),
        {"op": "create_bundle", "name": "deploys"},
        {"op": "put_policy_file", "bundle": "deploys", "file": "deploys_test.rego"},
    )
    assert issues(files, tmp_path) == []  # no warning either: it builds to WebAssembly
    tests = opa.run_tests(bundle_modules(files, "deploys"))
    assert [(t.name, t.outcome) for t in tests.results] == [
        ("test_example_delete_asks", "passed"),
        ("test_other_commands_have_no_opinion", "passed"),
    ]


def test_put_rename_and_delete_files() -> None:
    files, done = run(
        fixture_files(),
        {
            "op": "put_policy_file",
            "bundle": "python_uv",
            "file": "poetry.rego",
            "content": "package python_uv\n",
        },
        {"op": "rename_policy_file", "bundle": "python_uv", "file": "poetry.rego", "to": "tools.rego"},
        {
            "op": "put_policy_file",
            "bundle": "python_uv",
            "file": "tools.rego",
            "content": "package python_uv\n",
        },
        {"op": "delete_policy_file", "bundle": "python_uv", "file": "uv.rego"},
    )
    assert done == [
        "added policies/python_uv/poetry.rego",
        "renamed policies/python_uv/poetry.rego to policies/python_uv/tools.rego",
        "policies/python_uv/tools.rego is unchanged",
        "deleted policies/python_uv/uv.rego",
    ]
    assert [p for p in files if p.startswith("policies/python_uv/")] == ["policies/python_uv/tools.rego"]
    last = refused(files, {"op": "delete_policy_file", "bundle": "python_uv", "file": "tools.rego"})
    assert last.status == 409 and "delete the bundle instead" in last.message
    missing = {"op": "put_policy_file", "bundle": "nope", "file": "nope_test.rego", "content": ""}
    assert refused(files, missing).status == 404
    # A rule file in a bundle that does not exist makes it (the MCP tool's way to create one).
    files, done = run(files, {"op": "put_policy_file", "bundle": "deploys", "file": "main.rego"})
    assert done == ["added policy bundle deploys (policies/deploys/main.rego)"]
    assert files["policies/deploys/main.rego"].startswith(b"package deploys\n")
    bad_name = {"op": "put_policy_file", "bundle": "my-rules", "file": "a.rego", "content": ""}
    assert refused(files, bad_name).status == 422
    for bad in ("../x.rego", "notes.md", "a b.rego", "sub/samples.yaml", ".hidden.rego"):
        error = refused(files, {"op": "put_policy_file", "bundle": "python_uv", "file": bad, "content": ""})
        assert error.status == 422, bad
    exists = refused(
        files,
        {"op": "put_policy_file", "bundle": "python_uv", "file": "tools.rego", "content": "", "create": True},
    )
    assert exists.status == 409


def test_bad_bundle_names_are_refused() -> None:
    for name in ("Deploys", "my-bundle", "1st", "import", "deploys_test", "a/b"):
        error = refused(fixture_files(), {"op": "create_bundle", "name": name})
        assert error.status == 422, name
    taken = refused(fixture_files(), {"op": "create_bundle", "name": "universal"})
    assert taken.status == 409 and "exists already" in taken.message


# --- rename and delete --------------------------------------------------------------------------------------


def test_rename_a_bundle_updates_package_imports_and_settings(tmp_path: Path) -> None:
    files = fixture_files()
    files["policies/python_uv/python_uv_test.rego"] = (
        b"package python_uv_test\n\nimport data.python_uv\n\ntest_pip if {\n"
        b'\tcount(python_uv.decisions) == 1 with input as {"parsed": {"executable": "pip"}}\n}\n'
    )
    files["nodes/opco-sr/node.yaml"] += b"settings:\n  policies: {mode: extendable, add: [python_uv]}\n"
    files, done = run(
        files,
        {"op": "rename_bundle", "name": "python_uv", "to": "uv_only"},
        {"op": "rename_bundle", "name": "helpers", "to": "shared"},
    )
    assert done == [
        "renamed policy bundle python_uv to uv_only (policies/uv_only/); "
        "updated the policies of team-platform, opco-sr",
        "renamed policy bundle helpers to shared (policies/shared/)",
    ]
    assert policies_of(files, TEAM_PLATFORM) == {"mode": "locked", "bundles": ["uv_only"]}
    assert policies_of(files, "nodes/opco-sr/node.yaml") == {"mode": "extendable", "add": ["uv_only"]}
    golden("renamed_test.rego", files["policies/uv_only/uv_only_test.rego"])
    assert files["policies/uv_only/uv.rego"].startswith(b"package uv_only\n")
    assert b"import data.shared\n" in files["policies/universal/git.rego"]
    assert not any(p.startswith(("policies/python_uv/", "policies/helpers/")) for p in files)
    assert issues(files, tmp_path) == []  # with opa: the test still compiles (no warning)


def test_renamed_source_touches_only_the_package_and_data_references() -> None:
    source = (
        "package py\n\nimport data.py\nimport data.pyx\n\n# package py stays in a comment\nx := data.py.y\n"
    )
    assert renamed_source(source, "py", "python") == (
        "package python\n\nimport data.python\nimport data.pyx\n\n# package py stays in a comment\n"
        "x := data.python.y\n"
    )
    assert renamed_source("package py_test\n", "py", "python") == "package python_test\n"
    assert renamed_source("package pyx\n", "py", "python") == "package pyx\n"
    # An import without `as` is referred to by its last segment, which changes with it.
    aliased = "package t\n\nimport data.py as p\n\nx := p.y\ny := py.z\n"
    assert renamed_source(aliased, "py", "python") == aliased.replace("data.py", "data.python")
    plain = "package t\n\nimport data.py\n\nx := py.decisions\ny := my_py.z\n"
    assert renamed_source(plain, "py", "python") == (
        "package t\n\nimport data.python\n\nx := python.decisions\ny := my_py.z\n"
    )


def test_delete_refuses_a_bundle_in_use_unless_forced(tmp_path: Path) -> None:
    files = fixture_files()
    files["nodes/opco-nl/team-data/node.yaml"] += (
        b"settings:\n  policies: {mode: open, remove: [universal]}\n"
    )
    used = refused(files, {"op": "delete_bundle", "name": "universal"})
    assert used.status == 409
    assert used.message.startswith(
        "policy bundle universal is used by devleaps (bundles), team-data (remove)"
    )
    files, done = run(files, {"op": "delete_bundle", "name": "universal", "force": True})
    assert done == [
        "deleted policy bundle universal (1 files); took it out of the policies of devleaps, team-data"
    ]
    assert policies_of(files, TENANT) == {"mode": "locked"}
    assert policies_of(files, "nodes/opco-nl/team-data/node.yaml") == {"mode": "open"}
    assert valid(files, tmp_path) == []
    unused, done = run(fixture_files(), {"op": "delete_bundle", "name": "helpers"})
    assert done == ["deleted policy bundle helpers (1 files)"]


def test_a_broken_node_file_stops_a_rename() -> None:
    files = fixture_files() | {"nodes/opco-sr/node.yaml": b"kind: [\n"}
    error = refused(files, {"op": "rename_bundle", "name": "python_uv", "to": "uv"})
    assert error.status == 409 and "does not load" in error.message


def test_pack_bundles_are_read_only() -> None:
    files = fixture_files() | {"packs/py/policies/py_uv/uv.rego": b"package py_uv\n"}
    for op in (
        {"op": "put_policy_file", "bundle": "py_uv", "file": "uv.rego", "content": "package py_uv\n"},
        {"op": "rename_bundle", "name": "py_uv", "to": "mine"},
        {"op": "delete_bundle", "name": "py_uv"},
        {"op": "put_sample", "bundle": "py_uv", "sample": {"name": "x", "command": "pip install x"}},
    ):
        error = refused(files, op)
        assert (error.status, error.action) == (422, "subscription"), op
    taken = refused(files, {"op": "create_bundle", "name": "py_uv"})
    assert taken.status == 409 and "library pack py" in taken.message
    listed = {b["name"]: b for b in list_bundles(files)["bundles"]}
    assert listed["py_uv"]["read_only"] is True and listed["py_uv"]["pack"] == "py"
    assert get_file(files, "py_uv", "uv.rego")["read_only"] is True


def test_list_bundles_with_who_uses_them() -> None:
    files = fixture_files() | {"policies/universal/universal_test.rego": b"package universal_test\n"}
    body = list_bundles(files)
    assert body["references"] is True
    by_name = {b["name"]: b for b in body["bundles"]}
    assert sorted(by_name) == ["helpers", "python_uv", "universal"]
    assert by_name["universal"]["used_by"] == [{"node": "devleaps", "list": "bundles"}]
    assert by_name["universal"]["files"] == [
        {"file": "git.rego", "path": "policies/universal/git.rego", "kind": "rule", "size": 637},
        {
            "file": "universal_test.rego",
            "path": "policies/universal/universal_test.rego",
            "kind": "test",
            "size": 23,
        },
    ]
    assert (by_name["universal"]["rules"], by_name["universal"]["tests"]) == (1, 1)
    assert by_name["helpers"]["used_by"] == [] and by_name["helpers"]["samples"] is None
    one = get_file(files, "universal", "git.rego")
    assert one["content"].startswith("package universal") and one["kind"] == "rule"
    with pytest.raises(EditError):
        get_file(files, "universal", "nope.rego")


# --- samples ------------------------------------------------------------------------------------------------

PIP = {"name": "pip is refused", "command": "pip install requests", "expect": "deny", "reason": "uv"}


def test_put_sample_appends_and_keeps_the_file_as_written(tmp_path: Path) -> None:
    files, done = run(fixture_files(), {"op": "put_sample", "bundle": "python_uv", "sample": PIP})
    assert done == ["added sample 'pip is refused' to python_uv (policies/python_uv/samples.yaml)"]
    golden("samples_new.yaml", files["policies/python_uv/samples.yaml"])
    handwritten = (
        b"# Hand-written: keep this comment.\nnode: team-platform\nsamples:\n"
        b"- name: uv sync\n  command: uv sync   # inline comment\n"
    )
    files["policies/python_uv/samples.yaml"] = handwritten
    files, _ = run(files, {"op": "put_sample", "bundle": "python_uv", "sample": PIP})
    golden("samples_appended.yaml", files["policies/python_uv/samples.yaml"])
    assert files["policies/python_uv/samples.yaml"].startswith(handwritten)
    changed = PIP | {"expect": "ask"}
    files, done = run(files, {"op": "put_sample", "bundle": "python_uv", "sample": changed})
    assert done == ["changed sample 'pip is refused' of python_uv (policies/python_uv/samples.yaml)"]
    golden("samples_rewritten.yaml", files["policies/python_uv/samples.yaml"])
    files, done = run(files, {"op": "delete_sample", "bundle": "python_uv", "name": "uv sync"})
    assert done == ["removed sample 'uv sync' from python_uv"]
    parsed = samples.parse(files["policies/python_uv/samples.yaml"].decode())
    assert parsed.file is not None and parsed.file.node == "team-platform"
    assert [s.name for s in parsed.file.samples] == ["pip is refused"]
    assert valid(files, tmp_path) == []


def test_put_sample_refuses_a_broken_file_and_bad_samples() -> None:
    files = fixture_files() | {"policies/python_uv/samples.yaml": b"samples: [\n"}
    broken = refused(files, {"op": "put_sample", "bundle": "python_uv", "sample": PIP})
    assert broken.status == 409 and broken.message.startswith("policies/python_uv/samples.yaml:")
    with pytest.raises(ValueError, match="give command"):
        OPS.validate_python({"op": "put_sample", "bundle": "python_uv", "sample": {"name": "x"}})


def test_the_samples_format() -> None:
    text = (
        "node: team-platform\nsamples:\n"
        "  - name: pip\n    command: pip install x\n    expect: deny\n"
        "  - name: edit\n    tool: Edit\n    type: tool.post\n"
        "    input: {file_path: a.py}\n    expect: maybe\n"
        "  - name: pip\n    command: pip\n"
    )
    parsed = samples.parse(text)
    assert parsed.file is None
    assert [(p.line, p.message.split(":")[0]) for p in parsed.problems] == [(10, "samples.1.expect")]
    assert parsed.lines == (3, 6, 11)
    dupes = samples.parse(text.replace("expect: maybe", "expect: guidance"))
    assert [(p.line, p.message) for p in dupes.problems] == [(11, "samples.2.name: 'pip' is used twice")]
    both = samples.parse("samples:\n  - {name: x, command: ls, tool: Bash}\n")
    assert both.problems[0].message.startswith("samples.0: give command (a shell command) or tool")
    assert samples.parse("- a\n").problems[0].message.startswith("samples.yaml must be a mapping")
    assert samples.parse("samples: [\n").problems[0].message.startswith("invalid YAML")
    assert samples.parse("").file == samples.SamplesFile()


def test_expectations() -> None:
    sample = samples.Sample(name="x", command="pip install", expect="deny", reason="UV", policy_ids=["py"])
    assert samples.failures(sample, {"decision": "deny", "reason": "use uv", "policy_ids": ["py"]}) == []
    assert samples.failures(sample, {"decision": "ask", "reason": None, "policy_ids": []}) == [
        "expected deny, got ask",
        "the reason does not say 'UV' (it is: none)",
        "policy ids none do not include py",
    ]
    assert samples.expects(sample) and not samples.expects(samples.Sample(name="y", command="ls"))
    assert sample.tool_json() == {"name": "Bash", "kind": "shell", "input": {"command": "pip install"}}
    edit = samples.Sample(name="e", tool="Edit", input={"file_path": "a.py"}, type="tool.post")
    assert (
        edit.tool_json() == {"name": "Edit", "input": {"file_path": "a.py"}} and edit.label() == "Edit a.py"
    )


def test_the_sample_tool_kinds_are_tempas() -> None:
    assert samples.ToolKind.__args__ == TOOL_KINDS  # type: ignore[attr-defined]


# --- the validator ------------------------------------------------------------------------------------------


def test_test_files_are_not_policy_and_samples_are_checked(tmp_path: Path) -> None:
    files = fixture_files() | {
        "policies/python_uv/python_uv_test.rego": b"package python_uv_test\n\ntest_x if { true }\n",
        "policies/python_uv/other_test.rego": b"package somewhere_else\n",
        "policies/python_uv/samples.yaml": b"samples:\n  - name: x\n    command: ls\n    expect: nope\n",
    }
    found = issues(files, tmp_path)
    assert (
        "error policies/python_uv/other_test.rego:1: package must be 'python_uv' or 'python_uv_test' "
        "to match the bundle folder" in found
    )
    assert any(
        i.startswith("error policies/python_uv/samples.yaml:4: samples.yaml: samples.0.expect") for i in found
    )
    assert not any("python_uv_test.rego" in i for i in found)


@needs_opa
def test_a_test_that_does_not_compile_is_a_warning(tmp_path: Path) -> None:
    files = fixture_files() | {
        "policies/python_uv/python_uv_test.rego": b"package python_uv_test\n\ntest_x if {\n\tfoo ==\n}\n",
    }
    found = issues(files, tmp_path)
    assert [i for i in found if "python_uv_test" in i] == [
        "warning policies/python_uv/python_uv_test.rego:5: Rego test does not compile (opa check): "
        "rego_parse_error: unexpected } token"
    ]
