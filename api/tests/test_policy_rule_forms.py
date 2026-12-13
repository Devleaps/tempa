"""Rule sets written as sets (`decisions contains d if`, what OPA and WASM expect) and in the object form
(`decisions[d] if`, upstream's and older tenant bundles) give the same decisions in the same order
(TEMPA-123)."""

from pathlib import Path

import pytest

from policy.evaluation.parser import BashCommandParser
from policy.evaluation.rego import RegoEvaluator
from policy.server.enums import SourceClient
from policy.server.models import PostFileEditEvent, ToolUseEvent

RULES = """package demo

import rego.v1

decisions{head} if {{
    input.parsed.executable == "rm"
    decision := {{"action": "deny", "reason": "zz: rm removes files"}}
}}

decisions{head} if {{
    input.parsed.executable == "rm"
    decision := {{"action": "deny"}}
}}

decisions{head} if {{
    input.parsed.executable == "rm"
    decision := {{"action": "deny", "reason": "aa: never rm"}}
}}

decisions{head} if {{
    input.parsed.executable == "ls"
    decision := {{"action": "allow"}}
}}

guidances{guidance} if {{
    input.parsed.executable == "ls"
    guidance := {{"content": "ls is fine"}}
}}

guidance_activations{check} if {{
    endswith(input.file_path, ".py")
    check := "comment_ratio"
}}
"""


def evaluator(tmp_path: Path, form: str) -> RegoEvaluator:
    heads = (
        {"head": " contains decision", "guidance": " contains guidance", "check": " contains check"}
        if form == "set"
        else {"head": "[decision]", "guidance": "[guidance]", "check": "[check]"}
    )
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "rules.rego").write_text(RULES.format(**heads))
    return RegoEvaluator(policy_dir=str(tmp_path))


def bash(command: str) -> ToolUseEvent:
    return ToolUseEvent(
        session_id="s",
        source_client=SourceClient.CLAUDE_CODE,
        tool_name="Bash",
        tool_is_bash=True,
        command=command,
        parameters={"command": command},
        enabled_bundles=["demo"],
    )


@pytest.fixture
def both(tmp_path: Path) -> tuple[RegoEvaluator, RegoEvaluator]:
    (tmp_path / "set").mkdir()
    (tmp_path / "object").mkdir()
    return evaluator(tmp_path / "set", "set"), evaluator(tmp_path / "object", "object")


def test_decisions_and_their_order_match(both: tuple[RegoEvaluator, RegoEvaluator]) -> None:
    results = []
    for rego in both:
        event = bash("rm x")
        decisions = rego.evaluate(event, BashCommandParser.parse("rm x"), ["demo"])
        results.append([(d.action.value, d.reason) for d in decisions])
    assert results[0] == results[1]
    # The object form's key order (each element's JSON): a reason sorts before none.
    assert [reason for _, reason in results[0]] == ["aa: never rm", "zz: rm removes files", None]


def test_guidances_and_activations_match(both: tuple[RegoEvaluator, RegoEvaluator]) -> None:
    guidances = [
        [g.content for g in rego.evaluate_guidances(bash("ls"), BashCommandParser.parse("ls"), ["demo"])]
        for rego in both
    ]
    assert guidances == [["ls is fine"], ["ls is fine"]]
    edit = PostFileEditEvent(
        session_id="s",
        source_client=SourceClient.CLAUDE_CODE,
        file_path="app.py",
        operation="Write",
        enabled_bundles=["demo"],
    )
    activations = [rego.evaluate_guidance_activations(edit, ["demo"]) for rego in both]
    assert activations == [["comment_ratio"], ["comment_ratio"]]
