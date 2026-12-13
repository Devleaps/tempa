"""TEMPA-122 spike: a pytest plugin that records every shell command the policy tests send.

Load it while running the api test suite:

    PYTHONPATH=../docs/spikes/local-rego/py uv run pytest -q -p record_plugin policy/tests tests/test_policy_engine.py

It wraps the parser and the evaluator (the tests keep passing) and writes
docs/spikes/local-rego/out/recorded.json: one entry per distinct (command, bundles, cwd, workspace_root, home).
"""

import json
from pathlib import Path

from policy.evaluation import parser as parser_module
from policy.evaluation import rego as rego_module

OUT = Path(__file__).resolve().parents[1] / "out" / "recorded.json"

_seen: dict[str, dict] = {}
_commands: set[str] = set()


def _remember(entry: dict) -> None:
    _seen[json.dumps(entry, sort_keys=True)] = entry


_original_parse = parser_module.BashCommandParser.parse.__func__
_original_evaluate = rego_module.RegoEvaluator.evaluate


def _parse(cls, command):
    if isinstance(command, str):
        _commands.add(command)
    return _original_parse(cls, command)


def _evaluate(self, event, parsed, bundles):
    if event.command is not None:
        _remember(
            {
                "command": event.command,
                "bundles": list(bundles),
                "cwd": event.cwd,
                "workspace_root": event.workspace_root,
                "home": event.home,
            }
        )
    return _original_evaluate(self, event, parsed, bundles)


parser_module.BashCommandParser.parse = classmethod(_parse)
rego_module.RegoEvaluator.evaluate = _evaluate


def pytest_sessionfinish(session, exitstatus):
    recorded = {json.dumps(e, sort_keys=True) for e in _seen.values()}
    evaluated = {e["command"] for e in _seen.values()}
    # Commands that only reached the parser (parser tests, parse errors): evaluate them with the defaults
    for command in sorted(_commands - evaluated):
        entry = {"command": command, "bundles": ["universal"], "cwd": None, "workspace_root": None, "home": None}
        recorded.add(json.dumps(entry, sort_keys=True))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    cases = sorted((json.loads(e) for e in recorded), key=lambda e: (e["command"], json.dumps(e, sort_keys=True)))
    OUT.write_text(json.dumps(cases, indent=1))
    print(f"\nrecord_plugin: {len(cases)} cases ({len(_commands)} distinct commands) -> {OUT}")
