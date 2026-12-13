"""Tenant Rego runs in tempa-api's pod (TEMPA-129, docs/security/threat-model.md T-POL-1).

The draft's test runner (TEMPA-087) runs `opa test` on a tenant's own Rego. Before TEMPA-129 a policy editor
of any tenant could read tempa-api's environment through `opa.runtime()` (the database URL, the token secret,
the secret store's KEK: every tenant's data) and call `http.send` into the cluster (SSRF). The runner now
starts OPA with an empty environment and without the builtins that reach outside the policy.
"""

import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tempa_config import opa
from tempa_config.wasm import opa_binary, sandbox_env

needs_opa = pytest.mark.skipif(opa_binary() is None, reason="opa is not installed (CI installs it)")

CANARY = "zz-test-opa-sandbox-canary"


def passed(run: opa.RegoTestRun) -> list[str]:
    return [t.name for t in run.results if t.outcome == "passed"]


@needs_opa
def test_a_policy_test_cannot_read_tempa_apis_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_ZZ_CANARY", CANARY)
    leak = (
        "package leak_test\n\n"
        "test_env_is_visible if {\n"
        f'\topa.runtime().env.TEMPA_ZZ_CANARY == "{CANARY}"\n'
        "}\n"
    )
    run = opa.run_tests({"leak/leak_test.rego": leak})
    assert passed(run) == []
    assert CANARY not in repr(run)


class _Recorder(BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        _Recorder.hits.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the stdlib's signature
        return


@pytest.fixture
def internal_service() -> Iterator[str]:
    """A stand-in for an in-cluster service (the collector, ClickHouse, the cloud's metadata endpoint)."""
    _Recorder.hits = []
    server = HTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@needs_opa
@pytest.mark.parametrize(
    "call",
    [
        'http.send({"method": "get", "url": "%s/latest/meta-data"}).status_code == 200',
        'count(net.lookup_ip_addr("localhost")) > 0',
    ],
    ids=["http.send", "net.lookup_ip_addr"],
)
def test_a_policy_test_cannot_reach_the_network(internal_service: str, call: str) -> None:
    body = call % internal_service if "%s" in call else call
    ssrf = f"package ssrf_test\n\ntest_reaches_out if {{\n\t{body}\n}}\n"
    run = opa.run_tests({"ssrf/ssrf_test.rego": ssrf})
    assert passed(run) == []
    assert _Recorder.hits == []
    assert run.problems, "the module must be refused, not merely fail"


@needs_opa
def test_ordinary_policy_tests_still_run() -> None:
    rule = 'package deploys\n\ndefault decision := "allow"\n'
    test = (
        'package deploys_test\n\nimport data.deploys\n\ntest_allows if {\n\tdeploys.decision == "allow"\n}\n'
    )
    run = opa.run_tests({"deploys/deploys.rego": rule, "deploys/deploys_test.rego": test})
    assert passed(run) == ["test_allows"]
    assert run.problems == ()


def test_opa_gets_no_environment_of_tempa_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_DATABASE_URL", "postgresql://zz-test@db.example/tempa")
    assert set(sandbox_env()) <= {"PATH", "HOME", "TMPDIR"}
    assert "zz-test@db.example" not in repr(sandbox_env())
    assert os.environ["TEMPA_DATABASE_URL"]  # tempa-api itself keeps it
