"""Policy exceptions (TEMPA-278): the `policy_exceptions` setting turns a policy's deny or ask on one plain
shell command into allow. Pure: no I/O.

An exception applies only when the command has no shell metacharacters (no chains, pipes, redirects or
substitutions), matches the exception's command exactly or by its `<prefix>:*` word for word, and every
policy that decided the call is one the exception `waives`. A call another policy decides stays decided. The
MCP allowlist, the account policy, Tempa's own files and the offline rules are never waived: they do not go
through here. The CLI applies the same rule (`client/src/policy/exceptions.ts`); both run the table in
`schema/examples/policy-exceptions.json`.
"""

from collections.abc import Sequence

from tempa_api.schema.decision import Decision
from tempa_api.schema.profile import PolicyException
from tempa_config.model import SHELL_METACHARACTERS

EXCEPTION_POLICY_ID = "tempa/exception"
WAIVABLE_DECISIONS = ("deny", "ask")


def command_matches(rule: str, command: str) -> bool:
    """Whether `command` is the exception's command (`rule`): the same words, or for `<prefix>:*` the
    prefix's words followed by anything. A command with a shell metacharacter never matches."""
    if any(c in SHELL_METACHARACTERS for c in command):
        return False
    words = command.split()
    if not words:
        return False
    if rule.endswith(":*"):
        prefix = rule[:-2].split()
        return bool(prefix) and words[: len(prefix)] == prefix
    return words == rule.split()


def matching(
    exceptions: Sequence[PolicyException] | None, command: str, policy_ids: Sequence[str]
) -> PolicyException | None:
    """The first exception that waives every one of `policy_ids` for `command`; None without policy ids."""
    decided = set(policy_ids)
    if not decided or decided == {EXCEPTION_POLICY_ID}:
        return None
    for exception in exceptions or []:
        if exception.tool != "Bash" or not decided <= set(exception.waives):
            continue
        if command_matches(exception.command, command):
            return exception
    return None


def waive(decision: Decision, exceptions: Sequence[PolicyException] | None, command: str | None) -> Decision:
    """The decision after the profile's exceptions: allow, with `tempa/exception` and the waived policy ids,
    when one applies; the decision as it was otherwise."""
    if command is None or decision.decision not in WAIVABLE_DECISIONS:
        return decision
    exception = matching(exceptions, command, decision.policy_ids)
    if exception is None:
        return decision
    return Decision(
        decision="allow",
        reason=f"Tempa: an exception allows this command ({exception.command}), waiving "
        f"{', '.join(decision.policy_ids)}.",
        guidance=decision.guidance,
        policy_ids=[EXCEPTION_POLICY_ID, *decision.policy_ids],
        bundle_version=decision.bundle_version,
    )
