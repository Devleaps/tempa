"""The policy parity corpus (TEMPA-123): what the Python engine decides for every shell command the policy
tests send, so that the CLI's local evaluator (TypeScript parser and WASM) can be held to the same answers.

`corpus.json` holds one case per distinct (command, bundles, cwd, workspace root, home): the inputs, the
parsed command tree (`null` when the parser rejects the command, so no policy decides it), the decisions and
guidances of `evaluate_bash_rules` over the bundles in `api/policy/bundles`, and the outcome /v1/decide makes
of them (the strictest kind and the reason of its first decision, before the default). PyPI counts as
unreachable, so nothing depends on the network. Regenerate it with `recorder.py` (see there) after changing a
policy test, a bundle or the parser, and review the diff: a changed decision there changes production.
"""

import dataclasses
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from policy.evaluation import handlers
from policy.evaluation.parser import BashCommandParser, ParseError
from policy.evaluation.rego import PyPILookupError, RegoEvaluator, pypi_unreachable_reason
from policy.server.enums import SourceClient
from policy.server.mapper_utils import separate_results
from policy.server.models import PolicyDecision, PolicyGuidance, ToolUseEvent
from tempa_api.policy_engine import _combine, _Outcome

CORPUS = Path(__file__).with_name("corpus.json")
INPUT_KEYS = ("command", "bundles", "cwd", "workspace_root", "home")


class OfflineEvaluator(RegoEvaluator):
    """The engine with PyPI unreachable: the client asks the server for those commands, and gives this answer
    when the server cannot be reached (#603)."""

    def _fetch_pypi_metadata(self, package_name: str) -> dict[str, Any] | None:
        raise PyPILookupError(pypi_unreachable_reason(package_name))


def tree(parsed: Any) -> Any:
    """A ParsedCommand as JSON, without `original` and `pos` (source positions differ between parsers)."""

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in ("original", "pos")}
        if isinstance(node, list | tuple):
            return [strip(v) for v in node]
        return node

    return strip(dataclasses.asdict(parsed))


def run(case: dict[str, Any], evaluator: RegoEvaluator) -> dict[str, Any]:
    """The case's inputs with what the engine computes for them."""
    command = case["command"]
    try:
        parsed = tree(BashCommandParser.parse(command))
    except ParseError:
        parsed = None
    event = ToolUseEvent(
        session_id="parity",
        source_client=SourceClient.CLAUDE_CODE,
        tool_name="Bash",
        tool_is_bash=True,
        command=command,
        parameters={"command": command},
        enabled_bundles=case["bundles"],
        cwd=case["cwd"],
        workspace_root=case["workspace_root"],
        home=case["home"],
    )
    with handlers.using_evaluator(evaluator):
        results: list[PolicyDecision | PolicyGuidance] = list(handlers.evaluate_bash_rules(event))
    decisions = sorted(
        ({"action": r.action.value, "reason": r.reason} for r in results if isinstance(r, PolicyDecision)),
        key=lambda d: (d["action"], d["reason"] or ""),
    )
    guidances = sorted(r.content for r in results if isinstance(r, PolicyGuidance))
    # What /v1/decide makes of them, in the engine's order: the first deny or ask gives the reason.
    kind, reason = _combine(_Outcome(*separate_results(results)))
    return {
        **{k: case[k] for k in INPUT_KEYS},
        "parsed": parsed,
        "decisions": decisions,
        "guidances": guidances,
        "outcome": {"decision": kind, "reason": reason},
    }


def load() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(CORPUS.read_text())
    return cases


def write(cases: Iterable[dict[str, Any]]) -> None:
    ordered = sorted(cases, key=lambda c: (c["command"], json.dumps(c, sort_keys=True)))
    CORPUS.write_text(json.dumps(ordered, indent=1, ensure_ascii=False) + "\n")
