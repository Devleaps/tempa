"""Why a call was denied or asked, in words, for My decisions (TEMPA-258). The decision log keeps the policy
ids and never the message (`reason` may quote the command, docs/telemetry.md), so the words come from the
ids. Pure: no I/O."""

from collections.abc import Sequence

_VERB = {"deny": "denied this call", "ask": "asked you to confirm this call"}
_PAST = {"deny": "denied", "ask": "asked about"}

_TEMPA_RULES = {
    "tempa/default-decision": (
        "No policy covers this command, and your team's default for such commands is to {decision}."
    ),
    "tempa/mcp-allowlist": "This MCP server or tool is not in your team's profile.",
    "tempa/refused-bundles": (
        "Tempa could not evaluate your team's policies, so it denied the call to be safe. "
        "Your platform owner can fix the policies."
    ),
    "tempa/account-policy": (
        "Your coding tool is signed in with an account your company does not allow for this work."
    ),
    "tempa/own-files": (
        "The agent tried to reach Tempa's own folder (~/.tempa), which holds your login. It is off limits."
    ),
    "tempa/offline": "Tempa could not reach its server, and its offline rules {verb}.",
    "tempa/no-profile": (
        "Tempa had no profile for this repo (not logged in, or the server was out of reach), "
        "so it {past} the call."
    ),
}


def _and(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def decision_reason(decision: str, policy_ids: Sequence[str]) -> str:
    """One or two plain sentences: Tempa's own rules first, then the team's policy bundles by name."""
    verb = _VERB.get(decision, f"decided {decision} on this call")
    if not policy_ids:
        return f"Tempa's policies {verb}."
    parts: list[str] = []
    for rule in (p for p in policy_ids if p.startswith("tempa/")):
        text = _TEMPA_RULES.get(rule, "One of Tempa's own rules {verb}.")
        parts.append(text.format(decision=decision, verb=verb, past=_PAST.get(decision, decision)))
    bundles = [p for p in policy_ids if not p.startswith("tempa/")]
    if bundles:
        noun = "policy" if len(bundles) == 1 else "policies"
        parts.append(f"Your team's {_and(bundles)} {noun} {verb}.")
    return " ".join(parts)
