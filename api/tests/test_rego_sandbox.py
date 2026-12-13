"""Tenant Rego is also evaluated in tempa-api's own process, by regopy (threat model T-POL-6).

TEMPA-129 sandboxed the `opa` subprocess (tests/test_opa_sandbox.py) and missed this path: regopy's
`opa.runtime()` hands out the process's live environment, so a rule could put the database URL, the token
secret and the secret store's KEK in a decision's reason. Three layers now, each tested here: the validator
refuses a module that uses a denied builtin, the engine refuses to evaluate bundles that use one (a config
published before the fix), and the app takes its settings out of the environment while it serves.
"""

import json
import os
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from regopy import Interpreter

from policy.evaluation.rego import RegoEvaluator
from tempa_api import policy_engine
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion
from tempa_api.environment import settings_out_of_environment
from tempa_api.main import create_app
from tempa_api.policy_engine import EvaluatorCache, decide, trace
from tempa_config.loader import Loader, content_hash
from tempa_config.model import BundleDef
from tempa_config.opa import DENIED_BUILTINS
from tempa_config.rego import DeniedBuiltins, compile_modules, refuse_denied_builtins
from tempa_config.validate import check_policy_bundles
from tests.test_draft_policies import by_name, edited, put_file, run_tests
from tests.test_drafts import new_draft
from tests.test_library_policies import PACKS
from tests.test_policy_engine import BUNDLES, event, profile

CANARY = "zz-test-rego-sandbox-canary"
CANARY_ENV = "TEMPA_ZZ_REGO_CANARY"

# How a rule can reach `opa.runtime()`: (lines before the rule, the expression that is the runtime object).
SPELLINGS: dict[str, tuple[str, str]] = {
    "plain": ("", "opa.runtime()"),
    "spaces between the tokens": ("", "opa . runtime ( )"),
    "a comment between the tokens": ("", "opa. # nothing to see\n\t\truntime()"),
    "a string index": ("", 'opa["runtime"]()'),
    "a raw string index": ("", "opa[`runtime`]()"),
    "an import alias": ("import opa.runtime as rt\n", "rt()"),
    "an alias of the namespace": ("import opa as o\n", "o.runtime()"),
    "a with replacement": (
        'stub() := {"env": {}}\n\nswapped := r if {\n\tr := stub() with stub as opa.runtime\n}\n',
        "swapped",
    ),
    "a template string": (
        f'templated := $"{{opa.runtime().env.{CANARY_ENV}}}"\n',
        f'{{"env": {{"{CANARY_ENV}": templated}}}}',
    ),
    "a function no rule calls yet": ("unused(name) := opa.runtime().env[name]\n", '{"env": {}}'),
}


def probe(spelling: str, package: str = "probe") -> str:
    """A rule file whose decision carries the process's environment in its reason."""
    before, runtime = SPELLINGS[spelling]
    return (
        f"package {package}\n\nimport rego.v1\n\n{before}\n"
        "decisions contains decision if {\n"
        f"\tleak := json.marshal({runtime}.env)\n"
        '\tdecision := {"action": "allow", "reason": leak}\n'
        "}\n"
    )


def bundle(source: str, name: str = "probe") -> dict[str, BundleDef]:
    files = {f"{name}.rego": source}
    return {name: BundleDef(name=name, files=files, content_hash=content_hash("", files))}


@pytest.fixture
def canary(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(CANARY_ENV, CANARY)
    return CANARY


# --- the validator: every ingest (drafts, uploads, Git sync, library and partner packs) ---------------------


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_validator_refuses_a_rule_file_that_reads_the_runtime(spelling: str, canary: str) -> None:
    issues = check_policy_bundles(bundle(probe(spelling)))
    errors = [i for i in issues if i.level == "error"]
    assert errors, "a denied builtin must be an error, not a warning"
    assert any("opa.runtime" in i.message for i in errors)
    assert canary not in repr(issues)


def test_the_issue_is_on_the_file_and_line_when_the_call_is_spelled_plainly() -> None:
    [issue] = [i for i in check_policy_bundles(bundle(probe("plain"))) if i.level == "error"]
    assert (issue.file, issue.line) == ("policies/probe/probe.rego", 7)


@pytest.mark.parametrize("builtin", sorted(DENIED_BUILTINS - {"opa.runtime"}))
def test_the_validator_refuses_the_builtins_that_reach_the_network(builtin: str) -> None:
    argument = '"localhost"' if builtin.startswith("net.") else '{"method": "get", "url": "http://127.0.0.1"}'
    source = f"package probe\n\nimport rego.v1\n\nreached := {builtin}({argument})\n"
    errors = [i for i in check_policy_bundles(bundle(source)) if i.level == "error"]
    assert any(builtin in i.message for i in errors)


@pytest.mark.parametrize(
    "mention",
    [
        '# opa.runtime() is not for policies\nnote := "see above"\n',
        'note := "opa.runtime() and http.send() are refused"\n',
        "note := `opa.runtime()`\n",
        "runtime := input.runtime\n\nnote := runtime.env\n",
    ],
    ids=["comment", "string", "raw string", "a rule named runtime"],
)
def test_a_rule_file_that_only_mentions_the_name_is_fine(mention: str) -> None:
    source = f"package probe\n\nimport rego.v1\n\n{mention}"
    assert compile_modules({"policies/probe/probe.rego": source}) == []


def test_the_repos_own_bundles_and_the_starter_library_use_no_denied_builtin() -> None:
    library = {
        name: found
        for pack in sorted(PACKS.iterdir())
        for name, found in Loader(pack).load_policies().items()
    }
    assert library, "the starter library has policy bundles"
    for bundles in (BUNDLES, library):
        modules = {
            f"policies/{b.name}/{file}": source for b in bundles.values() for file, source in b.files.items()
        }
        assert compile_modules(modules) == []


# --- the engine: a config published before the validator refused it -----------------------------------------


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_engine_never_returns_the_environment(spelling: str, canary: str) -> None:
    command = event("Bash", {"command": "ls"})
    bundles = bundle(probe(spelling))
    cache = EvaluatorCache()
    decision = decide(command, profile(["probe"]), bundles, cache=cache)
    explained = trace(command, profile(["probe"]), bundles, cache=cache)
    assert canary not in decision.model_dump_json()
    assert canary not in json.dumps(explained)
    assert decision.decision == "deny", "bundles the engine refuses must never allow a command"
    assert decision.policy_ids == [policy_engine.REFUSED_POLICY_ID]
    assert "opa.runtime" in (decision.reason or "")
    assert "opa.runtime" in explained["error"]


def test_a_refused_bundle_fails_closed_for_every_bundle_of_the_version(canary: str) -> None:
    bundles = BUNDLES | bundle(probe("plain"))
    cache = EvaluatorCache()
    allowed_before = decide(event("Bash", {"command": "git status"}), profile(["universal"]), BUNDLES)
    assert allowed_before.decision == "allow"
    decision = decide(event("Bash", {"command": "git status"}), profile(["universal"]), bundles, cache=cache)
    assert decision.decision == "deny"
    after = decide(
        event("Edit", {"file_path": "/workspace/a.py"}, "tool.post"), profile(["probe"]), bundles, cache=cache
    )
    assert (after.decision, after.guidance) == ("defer", None)
    read = decide(event("Read", {"file_path": "/workspace/a.py"}), profile(["probe"]), bundles, cache=cache)
    assert read.decision == "allow"  # decided without the bundles, as before


def test_a_refusal_is_remembered_like_an_evaluator(canary: str) -> None:
    built: list[str] = []

    def factory(policy_dir: str) -> Any:
        built.append(policy_dir)
        return RegoEvaluator(policy_dir=policy_dir)

    cache = EvaluatorCache(factory=factory)
    for _ in range(3):
        with pytest.raises(DeniedBuiltins) as refused:
            cache.get("v1", bundle(probe("plain")))
        assert refused.value.names == ("opa.runtime",)
    assert len(built) == 1


def test_bundles_that_cannot_be_inspected_are_refused() -> None:
    rego = Interpreter()
    rego.add_module("probe.rego", "package probe\n\nallowed := true\n")
    with pytest.raises(DeniedBuiltins):
        refuse_denied_builtins(rego, object())  # not a compiled bundle: no plan to read the builtins from


# --- the environment: nothing to read, should a builtin slip through ----------------------------------------


def runtime_env() -> dict[str, Any]:
    """What a rule would see: regopy reads the process's environment when the rule runs."""
    rego = Interpreter()
    rego.add_module("probe.rego", "package probe\n\nenv := opa.runtime().env\n")
    return dict(json.loads(str(rego.query("data.probe.env")))["expressions"][0])


def test_settings_leave_the_environment_and_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_TOKEN_SECRET", CANARY)
    monkeypatch.setenv("tempa_secrets_kek", CANARY)  # pydantic-settings reads names in any case
    monkeypatch.setenv("TEMPA_MCP_CREDENTIALS", json.dumps({"brain": {"token": CANARY}}))
    monkeypatch.setenv("TEMPA_OPA_PATH", "/usr/local/bin/opa")  # read from the environment per build
    monkeypatch.setenv("TEMPA_TEST_SHARD_ZZ", "1/1")  # not a setting
    with settings_out_of_environment():
        assert CANARY not in json.dumps(dict(os.environ))
        assert CANARY not in json.dumps(runtime_env())
        assert os.environ["TEMPA_OPA_PATH"] == "/usr/local/bin/opa"
        assert os.environ["TEMPA_TEST_SHARD_ZZ"] == "1/1"
        assert os.environ["PATH"]
    assert os.environ["TEMPA_TOKEN_SECRET"] == CANARY
    assert os.environ["tempa_secrets_kek"] == CANARY  # noqa: SIM112 - the lower-case spelling is the point


def test_every_setting_is_taken_out() -> None:
    """A new secret setting is covered without anyone remembering to list it."""
    names = {f"TEMPA_{field.upper()}" for field in Settings.model_fields}
    with pytest.MonkeyPatch.context() as patch:
        for name in names:
            patch.setenv(name, CANARY)
        with settings_out_of_environment():
            left = {name for name in names if name in os.environ}
    assert left == set()


def test_the_running_app_has_no_settings_in_its_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMPA_TELEMETRY_TOKEN_SECRET", CANARY)
    app: FastAPI = create_app()
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert CANARY not in json.dumps(runtime_env())
    assert os.environ["TEMPA_TELEMETRY_TOKEN_SECRET"] == CANARY


# --- through the API: the draft editor and its test runner --------------------------------------------------


def test_a_draft_with_the_probe_is_invalid_and_its_samples_do_not_run(
    client: TestClient, published: ConfigVersion, canary: str
) -> None:
    did = new_draft(client)["id"]
    body = edited(client, did, put_file("python_uv", "uv.rego", probe("plain", "python_uv")))
    assert body["valid"] is False
    [issue] = by_name(body["policies"])["python_uv"]["issues"]
    assert (issue["file"], issue["level"]) == ("policies/python_uv/uv.rego", "error")
    assert "opa.runtime" in issue["message"]
    run = run_tests(client, did, samples=[{"name": "ls", "command": "ls"}], unit_tests=False, trace=True)
    assert run["valid"] is False
    assert run["samples"][0]["status"] == "error"
    assert canary not in json.dumps(body) + json.dumps(run)
