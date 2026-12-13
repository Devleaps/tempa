"""Compiles Rego bundles to one WebAssembly module with `opa build -t wasm` (TEMPA-123).

The CLI evaluates policies locally from this module (docs/policies.md, "Local evaluation"), so a config whose
bundles do not build is rejected by the validator, and tempa-api builds the module of every config version it
publishes. One module holds every bundle of a version, with one entrypoint per rule set a package defines
(`<package path>/decisions`, `/guidances`, `/guidance_activations`: the same rule sets the Python engine
queries); the profile's bundles select at evaluation time.

The `opa` binary is `TEMPA_OPA_PATH`, or `opa` on the PATH. Without one, `opa_binary()` is None and callers
skip the build: the validator says so, tempa-api serves profiles without a module (the CLI then asks
`/v1/decide`).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

OPA_PATH_ENV = "TEMPA_OPA_PATH"
RULE_SETS = ("decisions", "guidances", "guidance_activations")
BUILD_TIMEOUT_SECONDS = 120
_DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"


def sandbox_env() -> dict[str, str]:
    """The whole environment OPA runs with on tenants' Rego (TEMPA-129): a PATH, nothing of tempa-api's
    settings or secrets, which `opa.runtime()` would otherwise hand to the policy."""
    return {"PATH": os.environ.get("PATH") or _DEFAULT_PATH}


BUILD_FORMAT = "1"
"""Bumped when the build changes in a way the sources do not show (flags, entrypoint rules)."""

_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.MULTILINE)
_MISSING_ENTRYPOINT = re.compile(r'entrypoint "([^"]+)" does not refer to a rule')
_ERROR_LINE = re.compile(r"(?P<file>[^\s:]+\.rego):(?P<line>\d+): (?P<message>[^\n]+)")
_VERSION = re.compile(r"^Version:\s*(\S+)", re.MULTILINE)


class OpaUnavailable(RuntimeError):
    """No `opa` binary to build with."""


@dataclass(frozen=True)
class BuildProblem:
    file: str | None
    """The module's path as given to `build`, when OPA names one."""
    line: int | None
    message: str


class WasmBuildError(Exception):
    """OPA could not build the modules to WebAssembly."""

    def __init__(self, problems: list[BuildProblem]) -> None:
        super().__init__("; ".join(p.message for p in problems))
        self.problems = problems


@dataclass(frozen=True)
class PolicyModule:
    wasm: bytes
    sha256: str
    """Hex sha256 of `wasm`."""
    abi: str
    """The module's OPA WebAssembly ABI version, major.minor."""
    opa: str
    entrypoints: tuple[str, ...]


def opa_binary() -> str | None:
    configured = os.environ.get(OPA_PATH_ENV)
    if configured:
        return configured if Path(configured).is_file() else None
    return shutil.which("opa")


@lru_cache(maxsize=8)
def opa_version(opa: str) -> str:
    """The binary's version, asked once per process (the binary does not change under a running process)."""
    out = subprocess.run([opa, "version"], capture_output=True, text=True, check=True, timeout=30).stdout
    match = _VERSION.search(out)
    return match.group(1) if match else "unknown"


def source_hash(modules: Mapping[str, str], opa: str) -> str:
    """What a build depends on: the modules, the OPA version and the build format. Hex sha256."""
    canonical = json.dumps(
        {"modules": dict(modules), "opa": opa, "format": BUILD_FORMAT},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def candidate_entrypoints(modules: Mapping[str, str]) -> list[str]:
    """`<package>/<rule>` for every package and every rule set whose name its modules mention: a superset of
    the rules they define (OPA rejects an entrypoint without a rule, see `build`)."""
    sources: dict[str, list[str]] = {}
    for source in modules.values():
        for package in _PACKAGE.findall(source):
            sources.setdefault(package, []).append(source)
    return sorted(
        f"{package.replace('.', '/')}/{rule}"
        for package, texts in sources.items()
        for rule in RULE_SETS
        if any(re.search(rf"\b{rule}\b", text) for text in texts)
    )


_BUILT_MAX = 16
_built: OrderedDict[tuple[str, str], PolicyModule] = OrderedDict()
"""This process's last builds, by binary and `source_hash`. The validator and tempa-api build the same bundles
again and again (every validation, every publish), and a build is a deterministic function of that key."""


def build(modules: Mapping[str, str], opa: str | None = None, *, cache: bool = True) -> PolicyModule:
    """Build `modules` (path relative to the bundles root → Rego source) to one WebAssembly module.

    Raises OpaUnavailable without an `opa` binary and WasmBuildError when OPA rejects the modules; problems
    name the paths as given. A build this process made before comes from memory unless `cache` is off; only
    successful builds are kept.
    """
    binary = opa or opa_binary()
    if binary is None:
        raise OpaUnavailable(f"no opa binary: set {OPA_PATH_ENV} or put opa on the PATH")
    if not cache:
        return _build(modules, binary)
    key = (binary, source_hash(modules, opa_version(binary)))
    built = _built.get(key)
    if built is None:
        built = _build(modules, binary)
        _built[key] = built
        if len(_built) > _BUILT_MAX:
            _built.popitem(last=False)
    else:
        _built.move_to_end(key)
    return built


def _build(modules: Mapping[str, str], binary: str) -> PolicyModule:
    entrypoints = candidate_entrypoints(modules)
    if not entrypoints:
        rules = ", ".join(RULE_SETS)
        raise WasmBuildError([BuildProblem(None, None, f"no package defines any of {rules}")])
    with tempfile.TemporaryDirectory(prefix="tempa-wasm-") as tmp:
        root = Path(tmp) / "bundles"
        for path, source in modules.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source)
        out = Path(tmp) / "bundle.tar.gz"
        while True:
            args = [binary, "build", "-t", "wasm", "-o", str(out)]
            for entrypoint in entrypoints:
                args += ["-e", entrypoint]
            result = subprocess.run(
                [*args, "bundles"],
                cwd=tmp,
                capture_output=True,
                text=True,
                timeout=BUILD_TIMEOUT_SECONDS,
                env=sandbox_env() | {"HOME": tmp},
            )
            if result.returncode == 0:
                break
            output = f"{result.stdout}\n{result.stderr}"  # OPA prints errors on either, by version
            missing = _MISSING_ENTRYPOINT.search(output)
            if missing and missing.group(1) in entrypoints:
                # A rule set's name in a comment or another rule's body: not a rule after all.
                entrypoints.remove(missing.group(1))
                if entrypoints:
                    continue
            raise WasmBuildError(_problems(output))
        wasm = _extract_wasm(out)
    return PolicyModule(
        wasm=wasm,
        sha256=hashlib.sha256(wasm).hexdigest(),
        abi=wasm_abi(wasm),
        opa=opa_version(binary),
        entrypoints=tuple(entrypoints),
    )


def _problems(stderr: str) -> list[BuildProblem]:
    problems = [
        BuildProblem(
            m.group("file").removeprefix("bundles/"), int(m.group("line")), m.group("message").strip()
        )
        for m in _ERROR_LINE.finditer(stderr)
    ]
    if problems:
        return problems
    text = " ".join(line.strip() for line in stderr.splitlines() if line.strip()).removeprefix("error: ")
    return [BuildProblem(None, None, text or "opa build failed")]


def _extract_wasm(bundle: Path) -> bytes:
    with tarfile.open(bundle, "r:gz") as tar:
        for member in tar.getmembers():
            if member.name.lstrip("/") == "policy.wasm":
                handle = tar.extractfile(member)
                if handle is not None:
                    return handle.read()
    raise WasmBuildError([BuildProblem(None, None, "opa build wrote no policy.wasm")])


# --- the module's ABI version ------------------------------------------------------------------------------


def _uleb(data: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, pos


def _sleb(data: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            if byte & 0x40:
                result -= 1 << shift
            return result, pos


def _name(data: bytes, pos: int) -> tuple[str, int]:
    size, pos = _uleb(data, pos)
    return data[pos : pos + size].decode(), pos + size


def _limits(data: bytes, pos: int) -> int:
    flags, pos = _uleb(data, pos)
    _, pos = _uleb(data, pos)
    if flags & 1:
        _, pos = _uleb(data, pos)
    return pos


def wasm_abi(wasm: bytes) -> str:
    """`major.minor` from the module's exported globals `opa_wasm_abi_version` and
    `opa_wasm_abi_minor_version`, which OPA sets to constants. "unknown" when the module has none."""
    if wasm[:4] != b"\0asm":
        raise WasmBuildError([BuildProblem(None, None, "policy.wasm is not a WebAssembly module")])
    imported_globals = 0
    constants: list[int | None] = []
    exports: dict[str, int] = {}
    pos = 8
    while pos < len(wasm):
        section = wasm[pos]
        size, pos = _uleb(wasm, pos + 1)
        end = pos + size
        if section == 2:  # imports
            count, p = _uleb(wasm, pos)
            for _ in range(count):
                _, p = _name(wasm, p)
                _, p = _name(wasm, p)
                kind = wasm[p]
                p += 1
                if kind == 0:
                    _, p = _uleb(wasm, p)
                elif kind == 1:
                    p = _limits(wasm, p + 1)
                elif kind == 2:
                    p = _limits(wasm, p)
                else:
                    imported_globals += 1
                    p += 2
        elif section == 6:  # globals
            count, p = _uleb(wasm, pos)
            for _ in range(count):
                p += 2  # value type, mutability
                value: int | None = None
                if wasm[p] == 0x41:  # i32.const
                    value, p = _sleb(wasm, p + 1)
                while wasm[p] != 0x0B:  # anything else: skip to the expression's end
                    p += 1
                constants.append(value)
                p += 1
        elif section == 7:  # exports
            count, p = _uleb(wasm, pos)
            for _ in range(count):
                name, p = _name(wasm, p)
                kind = wasm[p]
                index, p = _uleb(wasm, p + 1)
                if kind == 3:
                    exports[name] = index
        pos = end

    def constant(name: str) -> int | None:
        index = exports.get(name)
        if index is None or index < imported_globals or index - imported_globals >= len(constants):
            return None
        return constants[index - imported_globals]

    major, minor = constant("opa_wasm_abi_version"), constant("opa_wasm_abi_minor_version")
    return "unknown" if major is None else f"{major}.{minor or 0}"
