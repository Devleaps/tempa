"""The engine still gives the shell command corpus's answers (TEMPA-312, see `command_corpus.py`).

Every case gives the answer bashlex gave, unless it records a reviewed `tree_sitter` difference; no recorded
difference may be more permissive than bashlex's answer.
"""

import json
from typing import Any

import pytest

from tests.policy_parity import command_corpus, corpus

# How strict an outcome is: defer leaves the decision to the harness, which asks.
STRICTNESS = {"allow": 0, "guidance": 0, "defer": 1, "ask": 2, "deny": 3}


@pytest.fixture(scope="module")
def cases() -> list[dict[str, Any]]:
    return command_corpus.load()


def test_corpus_is_broad(cases: list[dict[str, Any]]) -> None:
    assert len(cases) >= 400
    assert {c["command"] for c in cases} == set(command_corpus.COMMANDS)
    assert {"allow", "deny", "defer"} <= {c["outcome"]["decision"] for c in cases}
    assert any(c["parsed"] is None for c in cases), "commands the parser rejects are part of the contract"


def test_differences_are_reviewed_and_never_more_permissive(cases: list[dict[str, Any]]) -> None:
    assert {c["command"] for c in cases if "tree_sitter" in c} == set(command_corpus.REASONS)
    for case in cases:
        difference = case.get("tree_sitter")
        if difference is None:
            continue
        assert difference["reason"] != command_corpus.UNREVIEWED, f"{case['command']!r}: no reason recorded"
        before = STRICTNESS[case["outcome"]["decision"]]
        after = STRICTNESS[difference["outcome"]["decision"]]
        assert after >= before, f"{case['command']!r} is more permissive than under bashlex"


def test_engine_matches_the_corpus(cases: list[dict[str, Any]]) -> None:
    evaluator = corpus.OfflineEvaluator()
    differences = []
    for case in cases:
        actual = corpus.run(command_corpus.inputs(case["command"]), evaluator)
        for key, want in command_corpus.expected(case).items():
            if actual[key] != want:
                differences.append(
                    f"{case['command']!r} {key}:\n  corpus: {json.dumps(want)[:400]}\n"
                    f"  engine: {json.dumps(actual[key])[:400]}"
                )
    assert not differences, f"{len(differences)} difference(s):\n" + "\n".join(differences[:20])
