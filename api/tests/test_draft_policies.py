"""The policy editor on drafts (TEMPA-087): bundle operations through the API and MCP, compile issues on
their file and line, the test runner (Rego unit tests with and without opa, sample events on the draft next
to live, the decision trace), samples.yaml as regression tests on every change, library pack bundles
read-only, and who may do what."""

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from tempa_api.db.models import ConfigVersion
from tempa_config.wasm import OPA_PATH_ENV, opa_binary
from tests.test_config_upload import config_files, upload, zip_of
from tests.test_drafts import AUDITOR, DEV, LEAD, OWNER, OWNER_TOKEN, new_draft, put, read
from tests.test_mcp_server import call

TEAM = "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
needs_opa = pytest.mark.skipif(opa_binary() is None, reason="no opa binary")
MAKE = """package make_hints

import rego.v1

decisions contains decision if {
	input.parsed.executable == "make"
	decision := {"action": "allow"}
}

guidances contains guidance if {
	input.parsed.executable == "make"
	guidance := {"content": "make test runs the whole suite; make test-fast is quicker"}
}
"""
UNIT_TESTS = """package python_uv_test

import rego.v1

import data.python_uv

test_pip_is_denied if {
	count(python_uv.decisions) == 1 with input as {"parsed": {"executable": "pip"}}
}

test_uv_is_denied_too if {
	count(python_uv.decisions) == 1 with input as {"parsed": {"executable": "uv"}}
}
"""


def edit(client: TestClient, draft: str, *operations: dict[str, Any], **body: Any) -> Any:
    return client.post(
        f"/v1/config/drafts/{draft}/policies", json={"operations": list(operations), **body}, headers=OWNER
    )


def edited(client: TestClient, draft: str, *operations: dict[str, Any], **body: Any) -> dict[str, Any]:
    response = edit(client, draft, *operations, **body)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def run_tests(client: TestClient, draft: str, headers: dict[str, str] = OWNER, **body: Any) -> dict[str, Any]:
    response = client.post(f"/v1/config/drafts/{draft}/policies/test", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def by_name(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {b["name"]: b for b in body["bundles"]}


def put_file(bundle: str, file: str, content: str | None = None) -> dict[str, Any]:
    return {"op": "put_policy_file", "bundle": bundle, "file": file, "content": content}


# --- bundles and files --------------------------------------------------------------------------------------


def test_the_bundles_of_a_draft(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    body = client.get(f"/v1/config/drafts/{did}/policies", headers=LEAD).json()
    assert body["revision"] == 1 and body["references"] is True
    bundles = by_name(body)
    assert sorted(bundles) == ["helpers", "python_uv", "universal"]
    assert bundles["python_uv"]["used_by"] == [{"node": "team-platform", "list": "bundles"}]
    assert bundles["universal"]["files"][0]["kind"] == "rule" and bundles["universal"]["issues"] == []
    one = client.get(f"/v1/config/drafts/{did}/policies/universal/files/git.rego", headers=AUDITOR).json()
    assert one["content"].startswith("package universal") and one["read_only"] is False
    missing = client.get(f"/v1/config/drafts/{did}/policies/universal/files/nope.rego", headers=OWNER)
    assert missing.status_code == 404


def test_operations_change_the_draft_as_one_validated_revision(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    body = edited(
        client,
        did,
        {"op": "create_bundle", "name": "make_hints"},
        put_file("make_hints", "make_hints.rego", MAKE),
        {"op": "rename_bundle", "name": "python_uv", "to": "uv_only"},
        revision=1,
    )
    assert body["revision"] == 2 and body["valid"] is True
    assert body["applied"] == [
        "added policy bundle make_hints (policies/make_hints/make_hints.rego)",
        "changed policies/make_hints/make_hints.rego",
        "renamed policy bundle python_uv to uv_only (policies/uv_only/); "
        "updated the policies of team-platform",
    ]
    assert "policies: {mode: locked, bundles: [uv_only]}" in read(client, did, TEAM)["content"]
    assert sorted(by_name(body["policies"])) == ["helpers", "make_hints", "universal", "uv_only"]
    stale = edit(client, did, {"op": "delete_bundle", "name": "helpers"}, revision=1)
    assert stale.status_code == 409 and stale.json()["action"] == "reload"
    used = edit(client, did, {"op": "delete_bundle", "name": "universal"})
    assert used.status_code == 409 and "is used by devleaps (bundles)" in used.json()["detail"]
    forced = edited(client, did, {"op": "delete_bundle", "name": "universal", "force": True})
    assert forced["valid"] is True and "universal" not in by_name(forced["policies"])
    assert edit(client, did, {"op": "rename_everything"}).status_code == 422


def test_compile_errors_are_issues_on_their_line(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    broken = (
        "package python_uv\n\nimport rego.v1\n\ndecisions contains d if {\n\tinput.parsed.executable ==\n}\n"
    )
    body = edited(client, did, put_file("python_uv", "uv.rego", broken))
    assert body["valid"] is False
    [issue] = by_name(body["policies"])["python_uv"]["issues"]
    assert (issue["file"], issue["line"], issue["level"]) == ("policies/python_uv/uv.rego", 6, "error")
    assert issue["message"].startswith("Rego does not compile")
    one = client.get(f"/v1/config/drafts/{did}/policies/python_uv/files/uv.rego", headers=OWNER).json()
    assert one["issues"] == [issue]


@needs_opa
def test_what_only_opa_refuses_is_a_warning_on_its_line(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    unused = (
        "package python_uv\n\nimport rego.v1\n\n"
        "# METADATA\n# title: pip\n# description: No pip.\n# custom:\n#   decision: deny\n"
        "decisions contains decision if {\n"
        '\tinput.parsed.executable == "pip"\n\tevery key, value in input.parsed.options {\n'
        '\t\tvalue != "x"\n\t}\n\tdecision := {"action": "deny"}\n}\n'
    )
    body = edited(client, did, put_file("python_uv", "uv.rego", unused))
    assert body["valid"] is True
    [issue] = by_name(body["policies"])["python_uv"]["issues"]
    assert (issue["file"], issue["level"]) == ("policies/python_uv/uv.rego", "warning")
    assert issue["line"] in (12, 13) and "declared var key unused" in issue["message"]
    assert "opa build -t wasm" in issue["message"]


def test_pack_bundles_are_read_only(client: TestClient, published: ConfigVersion) -> None:
    files = config_files() | {"packs/py/policies/py_uv/uv.rego": b"package py_uv\n"}
    response = upload(client, zip_of(files), filename="with-pack.zip")
    assert response.status_code == 201, response.text
    did = response.json()["id"]
    assert (
        by_name(client.get(f"/v1/config/drafts/{did}/policies", headers=OWNER).json())["py_uv"]["pack"]
        == "py"
    )
    refused = edit(client, did, put_file("py_uv", "uv.rego", "package py_uv\n"))
    assert refused.status_code == 422 and refused.json()["action"] == "subscription"


# --- the test runner ----------------------------------------------------------------------------------------


@needs_opa
def test_unit_tests_run_with_opa(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    edited(client, did, put_file("python_uv", "python_uv_test.rego", UNIT_TESTS))
    body = run_tests(client, did, bundle="python_uv", saved_samples=False)
    tests = body["unit_tests"]
    assert (tests["status"], tests["passed"], tests["failed"]) == ("failed", 1, 1)
    assert [(r["name"], r["outcome"], r["line"]) for r in tests["results"]] == [
        ("test_pip_is_denied", "passed", 7),
        ("test_uv_is_denied_too", "failed", 11),
    ]
    assert tests["results"][0]["file"] == "policies/python_uv/python_uv_test.rego"
    assert body["summary"]["unit_tests"] == {"status": "failed", "passed": 1, "failed": 1}
    none = run_tests(client, did, bundle="universal", saved_samples=False)
    assert none["unit_tests"]["status"] == "none"
    edited(
        client, did, put_file("python_uv", "python_uv_test.rego", "package python_uv_test\n\ntest_x if {\n")
    )
    error = run_tests(client, did, bundle="python_uv")["unit_tests"]
    assert (
        error["status"] == "error" and error["issues"][0]["file"] == "policies/python_uv/python_uv_test.rego"
    )


def test_unit_tests_are_skipped_without_opa(
    client: TestClient, published: ConfigVersion, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(OPA_PATH_ENV, "/nonexistent/opa")
    did = new_draft(client)["id"]
    edited(client, did, put_file("python_uv", "python_uv_test.rego", UNIT_TESTS))
    tests = run_tests(client, did, bundle="python_uv")["unit_tests"]
    assert tests["status"] == "skipped" and "no opa binary" in tests["reason"]


def test_sample_events_on_the_draft_next_to_live(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    edited(
        client,
        did,
        put_file("make_hints", "make_hints.rego", MAKE),
        {
            "op": "put_policy_file",
            "bundle": "python_uv",
            "file": "uv.rego",
            "content": 'package python_uv\n\ndecisions[decision] if {\n\tinput.parsed.executable == "pip"\n'
            '\tdecision := {"action": "ask", "reason": "Prefer uv over pip"}\n}\n',
        },
    )
    samples = [
        {"name": "force push", "command": "git push --force", "expect": "deny"},
        {"name": "pip", "command": "pip install requests", "expect": "deny", "reason": "uv"},
        {"name": "status", "command": "git status", "expect": "allow"},
        {"name": "make", "command": "make test", "expect": "guidance", "guidance": "make test-fast"},
        {"name": "push", "command": "git push origin main"},
        {"name": "brain", "tool": "mcp__tempa__company-docs__search", "expect": "allow"},
        {"name": "edit", "tool": "Edit", "type": "tool.post", "input": {"file_path": "/workspace/a.md"}},
        {"name": "elsewhere", "command": "ls", "node": "nope"},
    ]
    body = run_tests(
        client, did, bundle="make_hints", node="team-platform", samples=samples, unit_tests=False
    )
    results = {r["name"]: r for r in body["samples"]}
    assert results["force push"]["status"] == "passed"
    assert results["force push"]["changed"] is False
    pip = results["pip"]
    assert pip["status"] == "failed" and pip["changed"] is True
    assert pip["failures"] == ["expected deny, got ask"]
    assert (pip["draft"]["decision"], pip["live"]["decision"]) == ("ask", "deny")
    assert pip["draft"]["policy_ids"] == ["python_uv"] and pip["live"]["reason"] == "Use uv instead of pip"
    assert results["status"]["status"] == "passed"
    make = results["make"]
    assert make["status"] == "passed" and make["draft"]["policy_ids"] == ["make_hints"]
    # The bundle under test runs on the node though no node uses it yet; live has no such bundle.
    assert make["draft"]["added"] == "make_hints" and make["live"]["added"] is None
    assert make["live"]["decision"] == "ask" and make["changed"] is True
    push = results["push"]
    assert (push["status"], push["draft"]["decision"]) == ("ran", "ask")
    assert push["draft"]["policy_ids"] == ["tempa/default-decision"]
    assert results["brain"]["status"] == "passed"
    assert results["edit"]["draft"]["decision"] == "defer"
    assert results["elsewhere"]["status"] == "error"
    assert results["elsewhere"]["draft"]["error"] == "no node 'nope' in this version"
    assert body["summary"]["samples"] == {"passed": 4, "failed": 1, "ran": 2, "error": 1, "changed": 2}
    assert body["live"]["ref"] == "fixture1"


def test_the_trace_explains_a_decision(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    sample = {"name": "chain", "command": "git status && pip install x"}
    body = run_tests(client, did, node="team-platform", samples=[sample], unit_tests=False, trace=True)
    [result] = body["samples"]
    trace = result["draft"]["trace"]
    assert (trace["kind"], trace["path"], trace["default_decision"]) == ("shell", "shell_rules", "ask")
    assert [b["name"] for b in trace["bundles"]] == ["universal", "python_uv"]
    assert trace["bundles"][1]["decisions"] == [{"action": "deny", "reason": "Use uv instead of pip"}]
    assert [(s["command"], s["decisions"]) for s in trace["segments"]] == [
        ("git status", [{"bundle": "universal", "action": "allow", "reason": None}]),
        ("pip install x", [{"bundle": "python_uv", "action": "deny", "reason": "Use uv instead of pip"}]),
    ]
    assert result["live"]["trace"]["bundles"] == trace["bundles"]
    mcp = run_tests(
        client, did, node="team-platform", samples=[{"name": "m", "tool": "mcp__tempa__nope__x"}], trace=True
    )["samples"][0]["draft"]
    assert mcp["trace"]["path"] == "mcp_allowlist" and mcp["trace"]["mcp"]["endpoint"] == "nope"
    assert mcp["decision"] == "deny" and mcp["policy_ids"] == ["tempa/mcp-allowlist"]


def test_an_invalid_draft_still_runs_its_unit_tests(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    edited(client, did, put_file("python_uv", "uv.rego", "package python_uv\n\nx if {\n"))
    body = run_tests(client, did, samples=[{"name": "pip", "command": "pip install x"}])
    assert body["valid"] is False
    [result] = body["samples"]
    assert result["status"] == "error" and result["draft"]["error"].startswith("the draft has 1 error(s)")
    assert result["live"]["decision"] == "deny"


def test_samples_yaml_is_a_regression_test_on_every_change(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    body = edited(
        client,
        did,
        {
            "op": "put_sample",
            "bundle": "python_uv",
            "sample": {"name": "pip", "command": "pip install x", "expect": "deny"},
        },
        {
            "op": "put_sample",
            "bundle": "python_uv",
            "sample": {"name": "status", "command": "git status", "expect": "allow"},
        },
    )
    assert body["warnings"] == 0
    saved = run_tests(client, did, bundle="python_uv", unit_tests=False)
    assert [(r["name"], r["status"], r["source"], r["line"]) for r in saved["samples"]] == [
        ("pip", "passed", "policies/python_uv/samples.yaml", 3),
        ("status", "passed", "policies/python_uv/samples.yaml", 6),
    ]
    assert saved["samples"][0]["node"] == "team-platform"  # the node that adds the bundle
    # A later change that breaks a sample shows up on the sample's line.
    body = edited(client, did, put_file("python_uv", "uv.rego", "package python_uv\n\nimport rego.v1\n"))
    [issue] = [i for i in body["issues"] if i["file"] == "policies/python_uv/samples.yaml"]
    assert (issue["line"], issue["level"]) == (3, "warning")
    assert issue["message"] == "sample 'pip' fails: expected deny, got ask"
    assert body["valid"] is True and body["publish"]["action"] != "fix"
    # A samples.yaml that is not in the format is an error.
    put(client, did, "policies/python_uv/samples.yaml", "samples:\n  - name: x\n")
    draft = client.get(f"/v1/config/drafts/{did}", headers=OWNER).json()
    [error] = [i for i in draft["issues"] if i["file"] == "policies/python_uv/samples.yaml"]
    assert error["level"] == "error" and error["line"] == 2


def test_the_preview_explains_with_the_drafts_current_bundles(
    client: TestClient, published: ConfigVersion
) -> None:
    did = new_draft(client)["id"]
    body = {"node": "team-platform", "tool": "Bash", "input": {"command": "pip install x"}}
    first = client.post(f"/v1/config/drafts/{did}/preview", json=body, headers=OWNER).json()
    assert first["explain"]["draft"]["decision"] == "deny"
    edited(client, did, put_file("python_uv", "uv.rego", "package python_uv\n\nimport rego.v1\n"))
    second = client.post(f"/v1/config/drafts/{did}/preview", json=body, headers=OWNER).json()
    assert second["explain"]["draft"]["decision"] == "ask"  # not the first revision's evaluator
    assert second["explain"]["live"]["decision"] == "deny"


# --- who may do what ----------------------------------------------------------------------------------------


def test_who_may_edit_and_test_policies(client: TestClient, published: ConfigVersion) -> None:
    did = new_draft(client)["id"]
    op = {"operations": [{"op": "create_bundle", "name": "x"}]}
    for reader in (LEAD, AUDITOR):
        assert client.get(f"/v1/config/drafts/{did}/policies", headers=reader).status_code == 200
        assert client.post(f"/v1/config/drafts/{did}/policies", json=op, headers=reader).status_code == 403
    assert client.get(f"/v1/config/drafts/{did}/policies", headers=DEV).status_code == 403
    assert client.get(f"/v1/config/drafts/{did}/policies").status_code == 401
    sample = {"name": "pip", "command": "pip install x"}
    own = run_tests(client, did, LEAD, node="team-platform", samples=[sample], unit_tests=False)
    assert own["samples"][0]["draft"]["decision"] == "deny"
    other = client.post(
        f"/v1/config/drafts/{did}/policies/test",
        json={"node": "team-data", "samples": [sample], "unit_tests": False},
        headers=LEAD,
    )
    assert other.status_code == 403  # a lead sees only their part of the tree, as in a preview


# --- MCP ----------------------------------------------------------------------------------------------------


def test_the_mcp_tools_edit_and_test_policies(client: TestClient, published: ConfigVersion) -> None:
    ok, draft = call(client, OWNER_TOKEN, "create_draft", title="Policies by an agent")
    assert ok, draft
    did = draft["id"]
    ok, body = call(client, OWNER_TOKEN, "draft_list_policy_bundles", draft_id=did)
    assert ok and sorted(b["name"] for b in body["bundles"]) == ["helpers", "python_uv", "universal"]
    ok, one = call(
        client, OWNER_TOKEN, "draft_get_policy_file", draft_id=did, bundle="universal", file="git.rego"
    )
    assert ok and one["content"].startswith("package universal")
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_put_policy_file",
        draft_id=did,
        bundle="make_hints",
        file="make.rego",
        content=MAKE,
    )
    assert ok and body["applied"] == ["added policy bundle make_hints (policies/make_hints/make.rego)"]
    ok, body = call(
        client,
        OWNER_TOKEN,
        "draft_test_policies",
        draft_id=did,
        bundle="make_hints",
        node="team-platform",
        samples=[{"name": "make", "command": "make test", "expect": "guidance"}],
        unit_tests=False,
    )
    assert ok and body["samples"][0]["status"] == "passed"
    ok, text = call(client, OWNER_TOKEN, "draft_delete_policy_bundle", draft_id=did, name="python_uv")
    assert not ok and "409: policy bundle python_uv is used by team-platform (bundles)" in text
    ok, body = call(
        client, OWNER_TOKEN, "draft_rename_policy_bundle", draft_id=did, name="python_uv", to="uv"
    )
    assert ok and body["valid"] is True
    ok, body = call(client, OWNER_TOKEN, "draft_delete_policy_bundle", draft_id=did, name="uv", force=True)
    assert ok and "uv" not in {b["name"] for b in body["policies"]["bundles"]}
