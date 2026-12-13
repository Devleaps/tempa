"""Compile-checks Rego bundles with regopy, the same interpreter tempa-api evaluates them with.

regopy evaluates a tenant's Rego inside tempa-api's process, and its `opa.runtime()` hands out the process's
environment (docs/security/threat-model.md T-POL-6). A module that uses a builtin of `opa.DENIED_BUILTINS` is
refused here, at validation, and again by the engine before it evaluates (`refuse_denied_builtins`). Which
builtins a module uses is read from the compiler's own plan, not from the source text: an alias, an import, a
`with` replacement or `opa["runtime"]` all resolve to the builtin's name there, and a string or a comment
that only mentions it does not.
"""

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from regopy import BundleFormat, Interpreter

from tempa_config.issues import Issue
from tempa_config.opa import DENIED_BUILTINS

_LOCATION = re.compile(r"\(error \d+:(?P<file>[^|]+)\|(?P<offset>\d+)\|")
_MESSAGE = re.compile(r"\(errormsg \d+:(?P<msg>[^)]*)\)")
_WHY_DENIED = "it reads the server's environment or reaches the network"


class DeniedBuiltins(Exception):
    """Rego that uses builtins Tempa does not allow (`names`), or whose builtins could not be read (no names):
    refused either way."""

    def __init__(self, names: Sequence[str] = ()) -> None:
        self.names = tuple(names)
        used = ", ".join(f"`{name}`" for name in self.names)
        super().__init__(
            f"the policies use {used}, which a policy may not use on Tempa ({_WHY_DENIED})"
            if self.names
            else "the builtins the policies use could not be checked"
        )


@contextlib.contextmanager
def _quiet_stderr():  # type: ignore[no-untyped-def]
    """regopy prints compile errors to fd 2 as well as raising; keep validator output clean."""
    saved = os.dup(2)
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 2)
        yield
    finally:
        os.dup2(saved, 2)
        os.close(devnull)
        os.close(saved)


def _line_of(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def used_builtins(rego: Interpreter, bundle: Any) -> set[str]:
    """Every builtin the modules of a compiled bundle refer to, called by a rule in use or not: the plan's
    `static.builtin_funcs`, which the compiler writes for all modules together."""
    with tempfile.TemporaryDirectory(prefix="tempa-rego-") as tmp:
        rego.save_bundle(tmp, bundle, BundleFormat.JSON)
        plan = json.loads((Path(tmp) / "plan.json").read_text())
    return {str(builtin["name"]) for builtin in plan["static"]["builtin_funcs"]}


def refuse_denied_builtins(rego: Interpreter, bundle: Any) -> None:
    """Raises `DeniedBuiltins` when the compiled bundle uses a denied builtin, and when the plan cannot be
    read: what cannot be checked is not evaluated."""
    try:
        used = used_builtins(rego, bundle)
    except Exception as exc:  # regopy raises its own errors; a plan of another shape is refused too
        raise DeniedBuiltins() from exc
    denied = sorted(used & DENIED_BUILTINS)
    if denied:
        raise DeniedBuiltins(denied)


def _denied_issues(modules: Mapping[str, str], denied: DeniedBuiltins) -> list[Issue]:
    """An error per denied builtin, on the lines that spell it plainly (`opa.runtime`); on the policies as a
    whole when it is spelled another way."""
    if not denied.names:
        return [Issue("policies", None, f"Rego bundles are refused: {denied}")]
    issues = []
    for name in denied.names:
        message = f"Rego uses `{name}`, which a policy may not use on Tempa: {_WHY_DENIED}"
        plain = re.compile(r"\b" + r"\s*\.\s*".join(re.escape(part) for part in name.split(".")) + r"\b")
        found = [
            Issue(path, number, message)
            for path, source in sorted(modules.items())
            for number, line in enumerate(source.splitlines(), start=1)
            if plain.search(line.split("#", 1)[0])
        ]
        issues += found or [Issue("policies", None, message)]
    return issues


def compile_modules(modules: dict[str, str]) -> list[Issue]:
    """Add every module to one interpreter, as tempa-api does, and report syntax and compile errors, and the
    builtins a policy may not use.

    `modules` maps the file path relative to the config repo to its source.
    """
    issues: list[Issue] = []
    rego = Interpreter()
    with _quiet_stderr():
        for path, source in sorted(modules.items()):
            try:
                rego.add_module(path, source)
            except Exception as exc:  # regopy raises RegoError with an s-expression description
                text = str(exc)
                loc = _LOCATION.search(text)
                msg = _MESSAGE.search(text)
                line = _line_of(source, int(loc.group("offset"))) if loc else None
                message = msg.group("msg") if msg else text.splitlines()[0]
                issues.append(Issue(path, line, f"Rego does not compile: {message}"))
        if issues:
            return issues
        # Before the query below, which runs the rules: a denied builtin is never evaluated, not even here.
        try:
            bundle = rego.build("data", [])
        except Exception as exc:  # regopy's RegoError: the modules do not compile into one plan
            message = (str(exc).splitlines() or ["no plan"])[0]
            return [Issue("policies", None, f"Rego bundles do not compile together: {message}")]
        try:
            refuse_denied_builtins(rego, bundle)
        except DeniedBuiltins as denied:
            return _denied_issues(modules, denied)
        # Modules can parse individually and still fail together (bad imports, conflicting rules).
        output = rego.query("data")
        if not output.ok():
            issues.append(Issue("policies", None, f"Rego bundles do not compile together: {output}"))
    return issues
