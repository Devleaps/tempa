"""The decision rules of a Rego bundle with their `# METADATA` annotations (#677): what the evidence report's
appendix lists, and what the config validator warns about."""

import shutil
from pathlib import Path

import pytest

from tempa_config import load_and_validate
from tempa_config.rule_metadata import DECISIONS, metadata_issues, rules_of

POLICY_BUNDLES = Path(__file__).parents[1] / "policy" / "bundles"
SHIPPED = ("universal", "python_uv", "python_pip", "demo_bundles", "helpers")
VALID = Path(__file__).parent / "fixtures" / "config" / "valid"

ANNOTATED = """package universal

# curl with a disallowed URL
# METADATA
# title: curl to another host
# description: >-
#   curl may only reach localhost and the policy server.
# custom:
#   decision: deny
decisions contains decision if {
\tinput.parsed.executable == "curl"
\tdecision := {
\t\t"action": "deny",
\t\t"reason": "By policy, curl is only allowed to \\"localhost\\"",
\t}
}

# METADATA
# title: Python file guidance
# description: Checks the comments of a Python file after an edit.
# custom:
#   decision: guidance
#   reason: Keep comments few and about the why.
#   id: comment-ratio
guidance_activations contains check if {
\tendswith(input.file_path, ".py")
\tcheck := "comment_ratio"
}
"""

UNANNOTATED = """package acme

# pip is not for us
decisions contains decision if {
\tinput.parsed.executable == "pip"
\tdecision := {"action": "deny", "reason": "Use uv instead of pip"}
}

decisions contains {"action": "allow"} if input.parsed.executable == "ls"

helper_rule if true
"""


def test_an_annotated_rule_has_its_title_description_decision_and_message() -> None:
    deny, guidance = rules_of({"network.rego": ANNOTATED})
    assert deny.json() == {
        "id": "network#1",
        "file": "network.rego",
        "line": 10,
        "title": "curl to another host",
        "description": "curl may only reach localhost and the policy server.",
        "decision": "deny",
        "message": 'By policy, curl is only allowed to "localhost"',
        "annotated": True,
    }
    assert deny.problems == ()
    assert (guidance.id, guidance.decision, guidance.message) == (
        "comment-ratio",
        "guidance",
        "Keep comments few and about the why.",
    )


def test_a_rule_without_metadata_is_described_from_its_code() -> None:
    deny, allow = rules_of({"acme.rego": UNANNOTATED})
    assert (deny.id, deny.line, deny.annotated, deny.title) == ("acme#1", 4, False, None)
    assert (deny.decision, deny.message) == ("deny", "Use uv instead of pip")
    assert (allow.id, allow.decision, allow.message) == ("acme#2", "allow", None)


def test_the_validator_warns_once_per_file_about_missing_metadata() -> None:
    [issue] = metadata_issues("policies/acme/acme.rego", UNANNOTATED)
    assert issue.level == "warning" and issue.line == 4
    assert "2 decision rules have no `# METADATA`" in issue.message and "lines 4, 9" in issue.message
    assert metadata_issues("policies/universal/network.rego", ANNOTATED) == []


@pytest.mark.parametrize(
    ("metadata", "problem"),
    [
        ("# title: [unclosed", "is not YAML"),
        ("# description: no title\n# custom:\n#   decision: deny", "no title"),
        ("# title: t\n# custom:\n#   decision: deny", "no description"),
        ("# title: t\n# description: d", "custom.decision"),
        ("# title: t\n# description: d\n# custom:\n#   decision: block", "custom.decision"),
        ("# title: t\n# description: d\n# custom:\n#   decision: allow", "but the rule decides deny"),
    ],
)
def test_bad_metadata_is_a_warning_on_its_rule(metadata: str, problem: str) -> None:
    source = (
        f"package acme\n\n# METADATA\n{metadata}\n"
        'decisions contains {"action": "deny", "reason": "no"} if input.parsed.executable == "x"\n'
    )
    [issue] = metadata_issues("policies/acme/acme.rego", source)
    assert issue.level == "warning" and problem in issue.message
    assert issue.line == len(source.splitlines())


def test_the_older_object_form_is_a_decision_rule_too() -> None:
    source = 'package p\n\ndecisions[decision] if {\n\tdecision := {"action": "ask", "reason": "Sure?"}\n}\n'
    [rule] = rules_of({"p.rego": source})
    assert (rule.line, rule.decision, rule.message) == (3, "ask", "Sure?")


@pytest.mark.parametrize("bundle", SHIPPED)
def test_every_decision_rule_tempa_ships_is_annotated(bundle: str) -> None:
    """The bundles copied from agent-policies-server carry title, description and decision on every rule
    (#677), and the decision matches what the rule does."""
    for path in sorted((POLICY_BUNDLES / bundle).glob("*.rego")):
        source = path.read_text()
        assert metadata_issues(path.name, source) == [], path.name
        for rule in rules_of({path.name: source}):
            assert rule.decision in DECISIONS and rule.title and rule.description, (path.name, rule.line)
            if rule.decision in ("deny", "ask", "guidance"):
                assert rule.message, (path.name, rule.line)


def test_the_config_validator_warns_only_for_the_tenants_own_bundles(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(VALID, repo)
    (repo / "policies" / "acme").mkdir()
    (repo / "policies" / "acme" / "acme.rego").write_text(UNANNOTATED)
    model, issues = load_and_validate(repo)
    assert model is not None
    assert [(i.file, i.level) for i in issues] == [("policies/acme/acme.rego", "warning")]
