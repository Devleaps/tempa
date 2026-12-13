"""TEMPA-122 spike: what the Python server computes for every recorded command.

Run from api/ after record_plugin.py has written out/recorded.json:

    PYTHONPATH=../docs/spikes/local-rego/py uv run python ../docs/spikes/local-rego/py/dump_cases.py

Writes out/cases.json with, per case: the parsed command tree (or the parse error), every Rego query the
evaluator ran (entrypoint, input document, normalised result) and the final decisions and guidances of
evaluate_bash_rules. PyPI enrichment is switched off on both sides, so the results do not depend on the
network.
"""

import dataclasses
import json
import sys
import time
from pathlib import Path

from policy.evaluation import handlers
from policy.evaluation.parser import BashCommandParser, ParseError
from policy.evaluation.rego import RegoEvaluator
from policy.server.enums import SourceClient
from policy.server.models import ToolUseEvent

HERE = Path(__file__).resolve().parents[1]
OUT = HERE / "out"

# The bundles compiled into build/policy.wasm (the patched copy is semantically identical)
evaluator = RegoEvaluator()
evaluator._fetch_pypi_metadata = lambda name: None  # type: ignore[method-assign]

queries: list[dict] = []
_original_query = evaluator._query_entrypoint


def normalise(rule: str, value):
    """regopy returns a set as [{"<json of element>": true}]; reduce it to sorted canonical JSON strings."""
    if not value:
        return []
    items = []
    for element in value:
        for key in element:
            items.append(json.dumps(json.loads(key), sort_keys=True) if rule != "guidance_activations" else key)
    return sorted(items)


def recording_query(bundle, rule, input_doc):
    result = _original_query(bundle, rule, input_doc)
    entrypoint = f"{bundle}/{rule}"
    if entrypoint in evaluator.entrypoints:
        queries.append({"entrypoint": entrypoint, "input": input_doc, "result": normalise(rule, result)})
    return result


evaluator._query_entrypoint = recording_query  # type: ignore[method-assign]


def tree(parsed):
    """ParsedCommand as JSON; `original` and `pos` are left out (positions differ per parser)."""
    data = dataclasses.asdict(parsed)

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k not in ("original", "pos")}
        if isinstance(node, (list, tuple)):
            return [strip(v) for v in node]
        return node

    return strip(data)


def main() -> None:
    recorded = json.loads((OUT / "recorded.json").read_text())
    cases = []
    parse_ms = []
    with handlers.using_evaluator(evaluator):
        for case in recorded:
            event = ToolUseEvent(
                session_id="spike",
                source_client=SourceClient.CLAUDE_CODE,
                tool_name="Bash",
                tool_is_bash=True,
                command=case["command"],
                parameters={"command": case["command"]},
                enabled_bundles=case["bundles"],
                cwd=case["cwd"],
                workspace_root=case["workspace_root"],
                home=case["home"],
            )
            try:
                start = time.perf_counter()
                parsed = tree(BashCommandParser.parse(case["command"]))
                parse_ms.append((time.perf_counter() - start) * 1000)
                parse_error = None
            except ParseError as exc:
                parsed, parse_error = None, str(exc)
            queries.clear()
            start = time.perf_counter()
            results = list(handlers.evaluate_bash_rules(event))
            elapsed = (time.perf_counter() - start) * 1000
            cases.append(
                {
                    **case,
                    "parsed": parsed,
                    "parse_error": parse_error,
                    "queries": list(queries),
                    "decisions": sorted(
                        json.dumps({"action": r.action.value, "reason": r.reason}, sort_keys=True)
                        for r in results
                        if hasattr(r, "action")
                    ),
                    "guidances": sorted(r.content for r in results if not hasattr(r, "action")),
                    "python_ms": round(elapsed, 3),
                }
            )
    (OUT / "cases.json").write_text(json.dumps(cases, indent=1))
    timings = sorted(c["python_ms"] for c in cases)
    parse_ms.sort()
    print(
        f"{len(cases)} cases, {sum(len(c['queries']) for c in cases)} Rego queries, "
        f"{sum(1 for c in cases if c['parse_error'])} parse errors; evaluate_bash_rules p50 "
        f"{timings[len(timings) // 2]:.2f} ms p95 {timings[int(len(timings) * 0.95)]:.2f} ms; "
        f"parse p50 {parse_ms[len(parse_ms) // 2]:.3f} ms p95 {parse_ms[int(len(parse_ms) * 0.95)]:.3f} ms",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
