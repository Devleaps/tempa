"""The copied engine fails closed (#603): a bundle that errors denies, a failed PyPI lookup never allows."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from policy.evaluation import rego
from policy.evaluation.rego import PyPILookupError, RegoEvaluator
from tempa_api.policy_engine import EvaluatorCache, decide
from tempa_config.loader import content_hash
from tempa_config.model import BundleDef
from tests.test_library_policies import BUNDLES as LIBRARY
from tests.test_policy_engine import BUNDLES, event, profile

# Both complete rules match every input: OPA stops with a conflict error at evaluation, not at compile time.
CONFLICT = """package broken

verdict := "allow" if input
verdict := "deny" if input

decisions contains {"action": verdict}
"""

# Allows `uv add` of any package without looking at its PyPI data.
UV_ANYTHING = """package uv_anything

decisions contains {"action": "allow"} if {
\tinput.parsed.executable == "uv"
\tinput.parsed.subcommand == "add"
}
"""


def bundle(name: str, source: str) -> BundleDef:
    files = {f"{name}.rego": source}
    return BundleDef(name=name, files=files, content_hash=content_hash("", files))


def with_bundles(**extra: str) -> dict[str, BundleDef]:
    return BUNDLES | {name: bundle(name, source) for name, source in extra.items()}


# The engine's bundles, a tenant rule that ignores PyPI, and the library's py_uv pack as a tenant installs it.
ALL = with_bundles(uv_anything=UV_ANYTHING) | {"py_uv": LIBRARY["py_uv"]}


def edit() -> Any:
    patch = [{"oldStart": 1, "oldLines": 0, "newStart": 1, "newLines": 1, "lines": ["+x = 1"]}]
    return event("Edit", {"file_path": "/workspace/app.py"}, "tool.post", {"structuredPatch": patch})


# --- a bundle that errors -----------------------------------------------------------------------------------


@pytest.mark.parametrize("default", ["allow", "ask"])
def test_a_shell_command_is_denied_when_a_bundle_errors(default: str) -> None:
    d = decide(
        event("Bash", {"command": "ls"}),
        profile(["broken"], default),
        with_bundles(broken=CONFLICT),
        cache=EvaluatorCache(),
    )
    assert d.decision == "deny"
    assert d.reason and "broken" in d.reason


def test_a_bundle_error_beats_an_allow_from_another_bundle() -> None:
    p = profile(["universal", "broken"], "allow")
    d = decide(
        event("Bash", {"command": "git status"}), p, with_bundles(broken=CONFLICT), cache=EvaluatorCache()
    )
    assert d.decision == "deny"
    assert d.reason and "broken" in d.reason


def test_a_file_edit_is_denied_when_a_bundle_errors() -> None:
    d = decide(edit(), profile(["broken"]), with_bundles(broken=CONFLICT), cache=EvaluatorCache())
    assert d.decision == "deny"
    assert d.reason and "broken" in d.reason


def test_a_file_edit_is_denied_when_the_evaluator_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: RegoEvaluator, bundle: str, input_doc: dict[str, Any]) -> Any:
        raise RuntimeError("interpreter failed")

    monkeypatch.setattr(RegoEvaluator, "_evaluate_bundle", boom)
    d = decide(edit(), profile(["universal"]), BUNDLES, cache=EvaluatorCache())
    assert d.decision == "deny"
    assert d.reason and "universal" in d.reason


# --- a PyPI lookup that fails -------------------------------------------------------------------------------


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to pypi.org", request=request)


def status(code: int) -> Any:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code, request=request)

    return answer


@pytest.fixture
def pypi(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Routes the engine's PyPI lookups to a handler the test sets, with nothing remembered from before."""

    def use(handler: Any) -> None:
        client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
        monkeypatch.setattr(rego, "_pypi_get", client.get)

    rego.clear_pypi_cache()
    yield use
    rego.clear_pypi_cache()


@pytest.mark.parametrize("handler", [unreachable, status(503), status(429)])
def test_the_lookup_raises_when_pypi_cannot_answer(pypi: Any, handler: Any) -> None:
    pypi(handler)
    with pytest.raises(PyPILookupError):
        RegoEvaluator()._fetch_pypi_metadata("httpx")


def test_a_package_pypi_does_not_know_is_not_found(pypi: Any) -> None:
    pypi(status(404))
    assert RegoEvaluator()._fetch_pypi_metadata("no-such-package") is None


@pytest.mark.parametrize(
    ("command", "bundles"),
    [
        ("uv add httpx", ["python_uv"]),
        ("pip install httpx", ["python_pip"]),
        ("uv add --dev httpx", ["py_uv"]),
        ("uv add httpx", ["uv_anything"]),
        ("uv add httpx", ["universal"]),
    ],
)
def test_an_install_is_denied_with_the_real_reason_when_pypi_is_unreachable(
    pypi: Any, command: str, bundles: list[str]
) -> None:
    pypi(unreachable)
    d = decide(event("Bash", {"command": command}), profile(bundles, "allow"), ALL, cache=EvaluatorCache())
    assert d.decision == "deny"
    assert d.reason == "Tempa could not reach PyPI to check the age of package 'httpx'. Try again later."


def test_a_rule_that_denies_anyway_keeps_its_reason_when_pypi_is_unreachable(pypi: Any) -> None:
    pypi(unreachable)
    d = decide(
        event("Bash", {"command": "pip install httpx"}),
        profile(["python_uv"]),
        BUNDLES,
        cache=EvaluatorCache(),
    )
    assert d.decision == "deny"
    assert d.reason and d.reason.startswith("Direct `pip` usage is not allowed")


def test_a_package_pypi_does_not_know_keeps_the_rule_reason(pypi: Any) -> None:
    pypi(status(404))
    d = decide(
        event("Bash", {"command": "uv add no-such-package"}),
        profile(["python_uv"]),
        BUNDLES,
        cache=EvaluatorCache(),
    )
    assert d.decision == "deny"
    assert d.reason and "not found on PyPI" in d.reason
