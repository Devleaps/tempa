"""Policy exceptions (TEMPA-278): the `policy_exceptions` setting waives the policies it names for one plain
shell command, and nothing else. The table in schema/examples/policy-exceptions.json is the CLI's too."""

import json
from pathlib import Path
from typing import Any

import pytest

from tempa_api.policy_engine import decide
from tempa_api.policy_exceptions import waive
from tempa_api.schema.decision import Decision
from tempa_api.schema.profile import PolicyException, Profile
from tempa_config.model import parse_settings
from tempa_config.validate import validate
from tests.test_policy_engine import BUNDLES, event, profile
from tests.test_profile_resolver import model, run

TABLE = json.loads((Path(__file__).parents[2] / "schema/examples/policy-exceptions.json").read_text())
WHY = {"node": "devleaps.team", "mode": "extendable", "version": "v1"}


def exceptions(entries: list[dict[str, Any]]) -> list[PolicyException]:
    return [PolicyException.model_validate(e | {"why": WHY}) for e in entries]


@pytest.mark.parametrize("case", TABLE["cases"], ids=lambda c: c["name"])
def test_the_shared_table(case: dict[str, Any]) -> None:
    decision = Decision(
        decision=case["decision"], reason="r", policy_ids=case["policy_ids"], bundle_version="v1"
    )
    out = waive(decision, exceptions(TABLE["exceptions"]), case["command"])
    assert (out.decision, out.policy_ids) == (case["expect"]["decision"], case["expect"]["policy_ids"])


def with_exceptions(base: Profile, entries: list[dict[str, Any]]) -> Profile:
    policies = base.policies.model_copy(update={"exceptions": exceptions(entries)})
    return base.model_copy(update={"policies": policies})


def bash(command: str, entries: list[dict[str, Any]], bundles: list[str] | None = None) -> Decision:
    p = with_exceptions(profile(bundles or ["universal", "python_uv"]), entries)
    return decide(event("Bash", {"command": command}), p, BUNDLES)


def test_an_exception_turns_the_named_policys_deny_into_allow() -> None:
    assert bash("pip install requests", []).decision == "deny"
    d = bash("pip install requests", [{"tool": "Bash", "command": "pip install:*", "waives": ["python_uv"]}])
    assert (d.decision, d.policy_ids) == ("allow", ["tempa/exception", "python_uv"])
    assert d.reason is not None and "exception" in d.reason


def test_a_policy_the_exception_does_not_name_still_denies() -> None:
    d = bash("pip install requests", [{"tool": "Bash", "command": "pip install:*", "waives": ["universal"]}])
    assert (d.decision, d.policy_ids) == ("deny", ["python_uv"])


def test_a_chain_is_not_waived_even_when_its_first_command_matches() -> None:
    entries = [{"tool": "Bash", "command": "pip install:*", "waives": ["python_uv"]}]
    assert bash("pip install requests && pip install flask", entries).decision == "deny"


def test_the_default_decision_can_be_waived_by_name() -> None:
    entries = [{"tool": "Bash", "command": "frobnicate --all", "waives": ["tempa/default-decision"]}]
    assert bash("frobnicate --all", []).decision == "ask"
    assert bash("frobnicate --all", entries).decision == "allow"
    assert bash("frobnicate --none", entries).decision == "ask"


def test_existing_permissions_allow_entries_change_nothing() -> None:
    p = profile(["universal", "python_uv"]).model_copy(
        update={"permissions": profile([]).permissions.model_copy(update={"allow": ["Bash(pip install:*)"]})}
    )
    assert decide(event("Bash", {"command": "pip install requests"}), p, BUNDLES).decision == "deny"


def test_mcp_and_non_shell_tools_are_never_waived() -> None:
    entries = [{"tool": "Bash", "command": "x:*", "waives": ["universal"]}]
    p = with_exceptions(profile(["universal"]), entries)
    d = decide(event("mcp__other__tool", {"command": "x"}), p, BUNDLES)
    assert (d.decision, d.policy_ids) == ("deny", ["tempa/mcp-allowlist"])


# --- resolution and validation ------------------------------------------------------------------------------

ENTRY = {"command": "terraform plan:*", "waives": ["a"]}


def test_exceptions_add_up_down_the_tree_with_their_why() -> None:
    m = model(
        tenant={"policy_exceptions": {"add": [ENTRY]}},
        team={"policy_exceptions": {"add": [{"command": "make dev", "waives": ["b"], "request": "r1"}]}},
    )
    got = run(m).policies.exceptions or []
    assert [(e.command, e.waives, e.why.node) for e in got] == [
        ("terraform plan:*", ["a"], "devleaps"),
        ("make dev", ["b"], "devleaps.opco.team"),
    ]
    assert got[1].request == "r1" and got[1].tool == "Bash"


def test_no_exceptions_resolve_to_none() -> None:
    assert run(model()).policies.exceptions is None


def test_a_locked_empty_setting_blocks_exceptions_below_it() -> None:
    m = model(
        tenant={"policy_exceptions": {"mode": "locked"}},
        team={"policy_exceptions": {"add": [ENTRY]}},
    )
    assert run(m).policies.exceptions is None
    issues = [i for i in validate(m) if i.level == "error"]
    assert any("policy_exceptions is locked at 'devleaps'" in i.message for i in issues)


def test_an_exception_must_waive_a_policy_the_config_has() -> None:
    m = model(team={"policy_exceptions": {"add": [{"command": "ls", "waives": ["nope"]}]}})
    assert any("'nope' is not a policy bundle" in i.message for i in validate(m))
    ok = model(team={"policy_exceptions": {"add": [{"command": "ls", "waives": ["tempa/default-decision"]}]}})
    assert not [i for i in validate(ok) if "policy bundle" in i.message]


@pytest.mark.parametrize("command", ["ls; id", "ls 'x'", "ls *", "a\nb", "echo ~"])
def test_metacharacters_are_refused_in_the_setting(command: str) -> None:
    with pytest.raises(ValueError, match="metacharacters"):
        parse_settings({"policy_exceptions": {"add": [{"command": command, "waives": ["a"]}]}})


def test_never_waivable_policies_are_refused_in_the_setting() -> None:
    for policy in ("tempa/mcp-allowlist", "tempa/account-policy", "tempa/own-files", "tempa/offline"):
        with pytest.raises(ValueError):
            parse_settings({"policy_exceptions": {"add": [{"command": "ls", "waives": [policy]}]}})
