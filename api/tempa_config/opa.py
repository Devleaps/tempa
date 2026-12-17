"""`opa check` and `opa test` on Rego modules (TEMPA-087), with the same `opa` binary as the WebAssembly build
(`wasm.opa_binary`): the validator checks the bundles' unit tests, the draft's test runner runs them.

Modules are given as path → source and written to a scratch folder under those paths, so OPA's file names are
the paths given. Raises `wasm.OpaUnavailable` without an `opa` binary.

The modules are a tenant's own code, run in tempa-api's pod (TEMPA-129, docs/security/threat-model.md
T-POL-1): OPA gets an empty environment (`opa.runtime()` would otherwise hand out the database URL and every
secret of the installation) and capabilities without the builtins that reach outside the policy (`http.send`
and `net.lookup_ip_addr` would be SSRF into the cluster). A module that calls one does not compile.
"""

import json
import re
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from tempa_config.wasm import BuildProblem, OpaUnavailable, opa_binary, opa_version, sandbox_env

TIMEOUT_SECONDS = 60
TEST_TIMEOUT = "10s"
"""Per test (`opa test --timeout`)."""
_LOAD_ERROR = re.compile(r"(?P<file>[^\s:]+\.rego):(?P<line>\d+): (?P<message>[^\n]+)")
DENIED_BUILTINS = frozenset({"http.send", "net.lookup_ip_addr", "opa.runtime"})
"""Builtins a tenant's Rego may not call on the server: network access and the process's environment."""


@dataclass(frozen=True)
class RegoTest:
    file: str
    line: int | None
    package: str
    """Without OPA's `data.` prefix."""
    name: str
    outcome: str
    """passed, failed, error or skipped."""
    message: str | None = None
    duration_ms: float = 0.0

    def json(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "package": self.package,
            "name": self.name,
            "outcome": self.outcome,
            "message": self.message,
            "duration_ms": round(self.duration_ms, 3),
        }


@dataclass(frozen=True)
class RegoTestRun:
    results: tuple[RegoTest, ...]
    problems: tuple[BuildProblem, ...]
    """What kept OPA from running the tests (a module that does not compile); no results then."""
    opa: str


def _binary(opa: str | None) -> str:
    binary = opa or opa_binary()
    if binary is None:
        raise OpaUnavailable("no opa binary: set TEMPA_OPA_PATH or put opa on the PATH")
    return binary


def _write(root: Path, modules: Mapping[str, str]) -> None:
    for path, source in modules.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)


@lru_cache(maxsize=4)
def _capabilities(binary: str) -> str:
    """This OPA's capabilities without `DENIED_BUILTINS` and with no network allowed, as JSON."""
    result = subprocess.run(
        [binary, "capabilities", "--current"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        env=sandbox_env(),
    )
    capabilities = json.loads(result.stdout)
    capabilities["builtins"] = [
        b for b in capabilities.get("builtins") or [] if b.get("name") not in DENIED_BUILTINS
    ]
    capabilities["allow_net"] = []
    return json.dumps(capabilities)


def _run(binary: str, args: list[str], modules: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="tempa-opa-") as tmp:
        root = Path(tmp) / "modules"
        _write(root, modules)
        capabilities = Path(tmp) / "capabilities.json"
        capabilities.write_text(_capabilities(binary))
        return subprocess.run(  # noqa: S603 - argv is built here, never from a shell string
            [binary, *args, "--capabilities", str(capabilities), "."],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            env=sandbox_env() | {"HOME": tmp},
        )


def _problems(output: str) -> tuple[BuildProblem, ...]:
    """OPA's errors from `--format json` output, else from its text."""
    start = output.find("{")
    if start != -1:
        try:
            data = json.loads(output[start:])
        except ValueError:
            data = None
        errors = data.get("errors") if isinstance(data, dict) else None
        if isinstance(errors, list) and errors:
            out = []
            for error in errors:
                location = error.get("location") or {}
                file = location.get("file")
                out.append(
                    BuildProblem(
                        str(file).removeprefix("./") if file else None,
                        location.get("row"),
                        f"{error.get('code', 'error')}: {error.get('message', '')}".strip(),
                    )
                )
            return tuple(out)
    found = tuple(
        BuildProblem(m.group("file").removeprefix("./"), int(m.group("line")), m.group("message").strip())
        for m in _LOAD_ERROR.finditer(output)
    )
    text = " ".join(line.strip() for line in output.splitlines() if line.strip())
    return found or (BuildProblem(None, None, text or "opa failed"),)


def check(modules: Mapping[str, str], opa: str | None = None) -> list[BuildProblem]:
    """`opa check`: parse and compile the modules together. The problems, by file and line; empty when they
    compile."""
    result = _run(_binary(opa), ["check", "--format", "json"], modules)
    if result.returncode == 0:
        return []
    return list(_problems(f"{result.stdout}\n{result.stderr}"))


def _outcome(raw: Mapping[str, Any]) -> tuple[str, str | None]:
    if raw.get("skip"):
        return "skipped", None
    error = raw.get("error")
    if error:
        message = error.get("message") if isinstance(error, dict) else str(error)
        return "error", str(message)
    if raw.get("fail"):
        return "failed", None
    return "passed", None


def run_tests(modules: Mapping[str, str], opa: str | None = None) -> RegoTestRun:
    """`opa test` on the modules (rule files and `*_test.rego`): a result per test rule, or the problems that
    kept the modules from loading."""
    binary = _binary(opa)
    version = opa_version(binary)
    result = _run(binary, ["test", "--format", "json", "--timeout", TEST_TIMEOUT], modules)
    try:
        raw = json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError:
        raw = None
    if not isinstance(raw, list):
        problems = check(modules, binary) or list(_problems(f"{result.stdout}\n{result.stderr}"))
        return RegoTestRun((), tuple(problems), version)
    results = []
    for item in raw:
        location = item.get("location") or {}
        outcome, message = _outcome(item)
        results.append(
            RegoTest(
                file=str(location.get("file", "")).removeprefix("./"),
                line=location.get("row"),
                package=str(item.get("package", "")).removeprefix("data."),
                name=str(item.get("name", "")),
                outcome=outcome,
                message=message,
                duration_ms=float(item.get("duration") or 0) / 1_000_000,
            )
        )
    results.sort(key=lambda r: (r.file, r.line or 0, r.name))
    return RegoTestRun(tuple(results), (), version)
