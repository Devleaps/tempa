"""The Python engine still gives the parity corpus's answers (TEMPA-123).

The CLI's local evaluator is held to the same corpus (client/ parity test), so a difference here means either
an intended change (regenerate the corpus with `recorder.py` and review the diff) or a regression.
"""

import json
from typing import Any

import pytest

from tests.policy_parity import corpus


@pytest.fixture(scope="module")
def cases() -> list[dict[str, Any]]:
    return corpus.load()


def test_corpus_covers_the_policy_tests(cases: list[dict[str, Any]]) -> None:
    assert len(cases) >= 700
    assert len({c["command"] for c in cases}) >= 650
    assert any(c["parsed"] is None for c in cases), "commands the parser rejects are part of the contract"
    actions = {d["action"] for c in cases for d in c["decisions"]}
    assert {"allow", "deny"} <= actions
    assert any(c["guidances"] for c in cases)


def test_engine_matches_the_corpus(cases: list[dict[str, Any]]) -> None:
    evaluator = corpus.OfflineEvaluator()
    differences = []
    for case in cases:
        actual = corpus.run(case, evaluator)
        for key in ("parsed", "decisions", "guidances", "outcome"):
            if actual[key] != case[key]:
                differences.append(
                    f"{case['command']!r} {key}:\n  corpus: {json.dumps(case[key])[:400]}\n"
                    f"  engine: {json.dumps(actual[key])[:400]}"
                )
    assert not differences, f"{len(differences)} difference(s):\n" + "\n".join(differences[:20])
