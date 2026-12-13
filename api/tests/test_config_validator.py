"""Config-as-code loader and validator (TEMPA-006).

`fixtures/config/valid` is a complete, valid tenant. Each folder in `fixtures/config/invalid/` holds an
`overlay/` that is copied over the valid repo and an `expected.json` with the error it must produce.
"""

import json
import shutil
from pathlib import Path

import pytest

from tempa_config import load_and_validate, wasm
from tempa_config.__main__ import main

FIXTURES = Path(__file__).parent / "fixtures" / "config"
VALID = FIXTURES / "valid"
INVALID_CASES = sorted(p.name for p in (FIXTURES / "invalid").iterdir() if p.is_dir())


def overlay(case: str, tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(VALID, repo)
    shutil.copytree(FIXTURES / "invalid" / case / "overlay", repo, dirs_exist_ok=True)
    return repo


def test_valid_fixture_loads_the_whole_repo() -> None:
    model, issues = load_and_validate(VALID)
    assert issues == []
    assert model is not None
    assert list(model.nodes) == [
        "devleaps",
        "opco-nl",
        "dept-delivery",
        "team-platform",
        "team-data",
        "opco-sr",
    ]
    team = model.nodes["team-platform"]
    assert team.path == ["devleaps", "opco-nl", "dept-delivery", "team-platform"]
    assert team.repos == ["github.com/Devleaps/shop", "github.com/Devleaps/billing-api"]
    assert set(model.standards) == {"git-and-pr", "security-basics", "python-fastapi"}
    assert model.skills["tdd-workflow"].files == {"checklist.md": "- [ ] red\n- [ ] green\n- [ ] refactor\n"}
    assert model.agents["reviewer"].description == "Reviews code changes for correctness and our standards"
    assert model.mcp["company-docs"].tools == ["search", "fetch"]
    assert set(model.policies) == {"universal", "python_uv", "helpers"}
    assert model.tenant.profile_ttl_seconds == 7 * 86400


def test_policies_bundles_alias_and_tightening_under_lock() -> None:
    model, _ = load_and_validate(VALID)
    assert model is not None
    # policies are locked at the tenant; a team may still add a bundle because that only tightens.
    assert model.nodes["team-platform"].settings["policies"].add == ["python_uv"]  # type: ignore[union-attr]


def test_snapshot_round_trips() -> None:
    from tempa_config.model import ConfigModel

    model, _ = load_and_validate(VALID)
    assert model is not None
    again = ConfigModel.model_validate(json.loads(model.model_dump_json()))
    assert again.model_dump() == model.model_dump()


@pytest.mark.parametrize("case", INVALID_CASES)
def test_invalid_case(case: str, tmp_path: Path) -> None:
    expected = json.loads((FIXTURES / "invalid" / case / "expected.json").read_text())
    model, issues = load_and_validate(overlay(case, tmp_path))
    assert model is None
    matching = [i for i in issues if i.file == expected["file"] and expected["message"] in i.message]
    assert matching, f"expected {expected}, got {[str(i) for i in issues]}"
    assert matching[0].line == expected["line"], str(matching[0])


def test_missing_tenant_file(tmp_path: Path) -> None:
    model, issues = load_and_validate(tmp_path)
    assert model is None
    assert [str(i) for i in issues] == ["tenant.yaml: error: tenant.yaml is missing"]


def test_cli_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)  # CI itself sets it
    assert main(["validate", str(VALID)]) == 0
    assert "config is valid" in capsys.readouterr().out
    assert main(["validate", str(overlay("bad-rego", tmp_path))]) == 1
    err = capsys.readouterr().err
    assert "policies/universal/broken.rego:4: error: Rego does not compile" in err


def test_cli_github_annotations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert main(["validate", str(overlay("locked-override", tmp_path))]) == 1
    err = capsys.readouterr().err
    assert "::error file=nodes/opco-nl/dept-delivery/team-platform/node.yaml,line=6::" in err


REGOPY_ONLY = """package universal

import rego.v1

# METADATA
# title: printenv
# description: Prints the environment unless an option names PATH.
# custom:
#   decision: allow
decisions[decision] if {
\tinput.parsed.executable == "printenv"
\tevery key, value in input.parsed.options {
\t\tvalue != "PATH"
\t}
\tdecision := {"action": "allow"}
}
"""
"""regopy accepts it; OPA (and so the CLI's WebAssembly) rejects the unused `key` (TEMPA-123)."""


def with_policy(tmp_path: Path, source: str) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(VALID, repo)
    (repo / "policies" / "universal" / "printenv.rego").write_text(source)
    return repo


@pytest.mark.skipif(wasm.opa_binary() is None, reason="opa is not installed (CI installs it)")
def test_bundles_that_do_not_compile_to_webassembly_are_a_warning(tmp_path: Path) -> None:
    """Not an error: the config stays valid and the CLI keeps asking /v1/decide (no local module)."""
    model, issues = load_and_validate(with_policy(tmp_path, REGOPY_ONLY))
    assert model is not None
    [issue] = issues
    assert issue.level == "warning"
    assert issue.file == "policies/universal/printenv.rego"
    assert issue.line in (12, 13)
    assert "does not compile to WebAssembly" in issue.message
    assert "declared var key unused" in issue.message
    assert "/v1/decide" in issue.message
    fixed = REGOPY_ONLY.replace("every key, value", "every _, value")
    model, issues = load_and_validate(with_policy(tmp_path / "fixed", fixed))
    assert issues == []
    assert model is not None


@pytest.mark.skipif(wasm.opa_binary() is None, reason="opa is not installed (CI installs it)")
def test_the_action_passes_with_a_warning_annotation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert main(["validate", str(with_policy(tmp_path, REGOPY_ONLY))]) == 0
    captured = capsys.readouterr()
    assert "config is valid" in captured.out
    assert "::warning file=policies/universal/printenv.rego,line=" in captured.err
    assert "::error" not in captured.err


def test_without_opa_the_webassembly_check_is_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv(wasm.OPA_PATH_ENV, str(tmp_path / "no-opa"))
    assert main(["validate", str(with_policy(tmp_path, REGOPY_ONLY))]) == 0
    captured = capsys.readouterr()
    assert "config is valid" in captured.out
    assert "WebAssembly build check skipped: no opa binary" in captured.err


def test_cli_validates_with_an_overlay_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    extra = tmp_path / "extra"
    (extra / "nodes" / "demo").mkdir(parents=True)
    (extra / "nodes" / "demo" / "node.yaml").write_text("kind: opco\nid: demo\nname: Demo\n")
    assert main(["validate", str(VALID), "--overlay", str(extra)]) == 0
    assert "config is valid: 7 nodes" in capsys.readouterr().out
    assert not (VALID / "nodes" / "demo").exists()  # the config repo itself is left alone
    (extra / "nodes" / "opco-nl").mkdir()
    (extra / "nodes" / "opco-nl" / "node.yaml").write_text("kind: opco\nid: opco-nl\n")
    assert main(["validate", str(VALID), "--overlay", str(extra)]) == 1
    assert (
        "overlay:nodes/opco-nl/node.yaml: error: the config repo already has this file"
        in capsys.readouterr().err
    )


def test_node_order_survives_unordered_storage() -> None:
    from tempa_config.model import ConfigModel

    model, _ = load_and_validate(VALID)
    assert model is not None
    data = json.loads(model.model_dump_json())
    data["nodes"] = dict(reversed(list(data["nodes"].items())))  # JSONB does not keep key order
    again = ConfigModel.model_validate(data)
    assert list(again.nodes) == list(model.nodes)


# --- work_references (TEMPA-033) --------------------------------------------------------------------------


def work_references(value: object) -> object:
    from tempa_config.model import ScalarSetting, parse_settings

    setting = parse_settings({"work_references": {"mode": "extendable", "value": value}})["work_references"]
    assert isinstance(setting, ScalarSetting)
    return setting.value


def test_work_references_accepts_keys_and_urls() -> None:
    refs = [
        {
            "tracker": "github",
            "pattern": "TEMPA-(\\d+)",
            "url": "https://github.com/Devleaps/tempa/issues/{key}",
        },
        {"tracker": "atlas", "pattern": "https://atlas\\.devleaps\\.nl/doc/[\\w-]+"},
    ]
    assert work_references(refs) == refs


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("TEMPA-\\d+", "must be a list"),
        ([{"pattern": "X-\\d+"}], "needs tracker and pattern"),
        ([{"tracker": "jira", "pattern": "X-\\d+", "title": "x"}], "needs tracker and pattern"),
        ([{"tracker": "Jira", "pattern": "X-\\d+"}], "short lowercase name"),
        ([{"tracker": "jira", "pattern": "X-(\\d+"}], "not a valid regular expression"),
        ([{"tracker": "jira", "pattern": "(?P<key>X-\\d+)"}], "JavaScript does not support"),
        ([{"tracker": "jira", "pattern": "(X)-(\\d+)"}], "one group"),
        ([{"tracker": "jira", "pattern": "X-\\d+", "url": "http://jira/{key}"}], "https URL with {key}"),
        ([{"tracker": "jira", "pattern": "X-\\d+", "url": "https://jira/browse"}], "https URL with {key}"),
    ],
)
def test_work_references_rejects(value: object, message: str) -> None:
    with pytest.raises(ValueError, match=message.replace("{", "\\{").replace("}", "\\}")):
        work_references(value)


# --- steps.yaml (TEMPA-034) -------------------------------------------------------------------------------


def test_default_step_model_without_steps_yaml() -> None:
    model, _ = load_and_validate(VALID)
    assert model is not None
    assert [s.id for s in model.steps.steps] == ["refine", "design", "develop", "review", "deliver"]
    develop = next(s for s in model.steps.steps if s.id == "develop")
    assert [sub.id for sub in develop.sub_steps] == ["build", "test", "security", "docs"]


def test_steps_yaml_replaces_the_default(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(VALID, repo)
    (repo / "steps.yaml").write_text(
        "steps:\n"
        "  - { id: build, sub_steps: [code, test] }\n"
        "  - { id: ship, label: Ship it }\n"
        "rules:\n"
        "  - { step: build.test, tool: Bash, command: pytest }\n"
    )
    model, issues = load_and_validate(repo)
    assert issues == [] and model is not None
    assert [(s.id, s.label) for s in model.steps.steps] == [("build", None), ("ship", "Ship it")]
    assert model.steps.rules[0].step == "build.test"


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ({"steps": []}, "must not be empty"),
        ({"steps": [{"id": "a"}, {"id": "a"}]}, "unique"),
        ({"steps": [{"id": "a", "sub_steps": ["x", "x"]}]}, "sub-step ids of 'a' must be unique"),
        ({"steps": [{"id": "a"}], "rules": [{"step": "b", "tool": "Bash"}]}, "is not a step"),
        ({"steps": [{"id": "a"}], "rules": [{"step": "a", "tool": "(?P<t>Bash)"}]}, "JavaScript"),
        ({"steps": [{"id": "a"}], "rules": [{"step": "a", "tool": "Bash", "command": "("}]}, "not a valid"),
        ({"steps": [{"id": "Develop"}]}, "String should match pattern"),
    ],
)
def test_steps_yaml_rejects(steps: dict[str, object], message: str) -> None:
    from pydantic import ValidationError

    from tempa_config.model import StepsFile

    with pytest.raises(ValidationError, match=message.replace("(", "\\(")):
        StepsFile.model_validate(steps)


@pytest.mark.parametrize(
    ("tool", "command", "path", "step"),
    [
        ("Bash", "gh pr merge 82 --squash", None, "deliver.merged"),
        ("Bash", "gh pr create --fill", None, "review.pr-open"),
        ("Bash", "gh pr checks 82", None, "review.ci"),
        ("Bash", "semgrep --config auto", None, "develop.security"),
        ("Bash", "cd api && uv run pytest -q", None, "develop.test"),
        ("Bash", "pnpm --filter @tempa/web test", None, "develop.test"),
        ("Bash", "pnpm test", None, "develop.test"),
        ("Bash", "pnpm install && make lint", None, None),
        ("Edit", None, "docs/operations.md", "develop.docs"),
        ("Write", None, "api/tests/test_work.py", "develop.test"),
        ("Edit", None, "web/src/lib/work.test.ts", "develop.test"),
        ("MultiEdit", None, "web/src/lib/work.ts", "develop.build"),
        ("Read", None, "web/src/lib/work.ts", None),
    ],
)
def test_default_step_rules(tool: str, command: str | None, path: str | None, step: str | None) -> None:
    """Each default rule on an example, first match wins, the way the CLI evaluates them."""
    import re

    from tempa_config.model import DEFAULT_STEPS, StepRule

    def matches(r: StepRule) -> bool:
        if not re.fullmatch(r.tool, tool):
            return False
        if r.command and not (command and re.search(r.command, command)):
            return False
        return not (r.path and not (path and re.search(r.path, path)))

    found = next((r.step for r in DEFAULT_STEPS.rules if matches(r)), None)
    assert found == step
