"""Regenerates the parity corpus (`corpus.json`) from the commands the policy tests send. A pytest plugin;
from `api/`:

    uv run pytest -q -p tests.policy_parity.recorder policy/tests tests/test_policy_engine.py

It wraps the parser and the evaluator while the tests run (they keep passing), remembers every distinct
(command, bundles, cwd, workspace root, home), and at the end writes what the engine computes for each, with
the bundles in `api/policy/bundles` and PyPI unreachable. Commands that only reached the parser (parser
tests, parse errors) are added with the default bundle and no directories. The database tests are left out
(the variable that enables them is cleared), so the corpus does not depend on the environment.
"""

import json
import os
from typing import Any

import pytest

from policy.evaluation import parser as parser_module
from policy.evaluation import rego as rego_module
from tests.policy_parity import corpus

# Read by tests/conftest.py, which pytest imports after this plugin.
os.environ.pop("TEMPA_TEST_DATABASE_URL", None)

_seen: dict[str, dict[str, Any]] = {}
_commands: set[str] = set()

_original_parse = parser_module.BashCommandParser.parse.__func__  # type: ignore[attr-defined]
_original_evaluate = rego_module.RegoEvaluator.evaluate


def _parse(cls: Any, command: Any) -> Any:
    if isinstance(command, str):
        _commands.add(command)
    return _original_parse(cls, command)


def _evaluate(self: Any, event: Any, parsed: Any, bundles: list[str]) -> Any:
    if event.command is not None:
        entry = {
            "command": event.command,
            "bundles": list(bundles),
            "cwd": event.cwd,
            "workspace_root": event.workspace_root,
            "home": event.home,
        }
        _seen[json.dumps(entry, sort_keys=True)] = entry
    return _original_evaluate(self, event, parsed, bundles)


parser_module.BashCommandParser.parse = classmethod(_parse)  # type: ignore[method-assign,assignment]
rego_module.RegoEvaluator.evaluate = _evaluate  # type: ignore[method-assign]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    parser_module.BashCommandParser.parse = classmethod(_original_parse)  # type: ignore[method-assign,assignment]
    rego_module.RegoEvaluator.evaluate = _original_evaluate  # type: ignore[method-assign]
    if exitstatus != 0:
        print("\nrecorder: tests failed, corpus left unchanged")
        return
    inputs = dict(_seen)
    evaluated = {e["command"] for e in _seen.values()}
    for command in sorted(_commands - evaluated):
        entry = {
            "command": command,
            "bundles": ["universal"],
            "cwd": None,
            "workspace_root": None,
            "home": None,
        }
        inputs[json.dumps(entry, sort_keys=True)] = entry
    evaluator = corpus.OfflineEvaluator()
    cases = [corpus.run(case, evaluator) for case in inputs.values()]
    corpus.write(cases)
    print(f"\nrecorder: {len(cases)} cases ({len(_commands)} distinct commands) -> {corpus.CORPUS}")
