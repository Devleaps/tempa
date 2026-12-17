"""The reason My decisions shows for a deny or an ask (TEMPA-258): derived from the policy ids, because the
decision log keeps no message (it may quote the command)."""

import pytest

from tempa_api.decision_reasons import decision_reason


@pytest.mark.parametrize(
    ("decision", "policy_ids", "reason"),
    [
        ("deny", ["python_uv"], "Your team's python_uv policy denied this call."),
        ("ask", ["python_uv"], "Your team's python_uv policy asked you to confirm this call."),
        (
            "deny",
            ["universal", "python_uv"],
            "Your team's universal and python_uv policies denied this call.",
        ),
        (
            "deny",
            ["tempa/default-decision"],
            "No policy covers this command, and your team's default for such commands is to deny.",
        ),
        (
            "ask",
            ["tempa/default-decision"],
            "No policy covers this command, and your team's default for such commands is to ask.",
        ),
        ("deny", ["tempa/mcp-allowlist"], "This MCP server or tool is not in your team's profile."),
        (
            "deny",
            ["tempa/refused-bundles"],
            "Tempa could not evaluate your team's policies, so it denied the call to be safe. Your platform "
            "owner can fix the policies.",
        ),
        (
            "deny",
            ["tempa/account-policy"],
            "Your coding tool is signed in with an account your company does not allow for this work.",
        ),
        (
            "deny",
            ["tempa/own-files"],
            "The agent tried to reach Tempa's own folder (~/.tempa), which holds your login. "
            "It is off limits.",
        ),
        (
            "ask",
            ["tempa/offline"],
            "Tempa could not reach its server, and its offline rules asked you to confirm this call.",
        ),
        (
            "deny",
            ["tempa/no-profile"],
            "Tempa had no profile for this repo (not logged in, or the server was out of reach), "
            "so it denied the call.",
        ),
        ("deny", [], "Tempa's policies denied this call."),
        ("deny", ["tempa/something-new"], "One of Tempa's own rules denied this call."),
    ],
)
def test_reason(decision: str, policy_ids: list[str], reason: str) -> None:
    assert decision_reason(decision, policy_ids) == reason


def test_a_tempa_rule_and_a_bundle_together_name_both() -> None:
    assert decision_reason("deny", ["tempa/default-decision", "universal"]) == (
        "No policy covers this command, and your team's default for such commands is to deny. "
        "Your team's universal policy denied this call."
    )
