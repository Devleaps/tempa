"""Semantic validation of a loaded config: references, uniqueness, tree shape, mode rules and Rego."""

import re
from collections.abc import Mapping
from pathlib import Path

from tempa_config import opa, wasm
from tempa_config.issues import Issue
from tempa_config.loader import Loader
from tempa_config.model import (
    COLLECTION_KEYS,
    KIND_RANK,
    PACKS_DIR,
    PERMISSIONS_KEY,
    BundleDef,
    CollectionSetting,
    ConfigModel,
    NodeDef,
    PermissionsSetting,
    PolicyExceptionsSetting,
    ScalarSetting,
    Setting,
)
from tempa_config.rego import compile_modules
from tempa_config.repos import repo_key
from tempa_config.rule_metadata import metadata_issues

_PACKAGE = re.compile(r"^package\s+([A-Za-z0-9_.]+)", re.M)


def load_and_validate(root: Path) -> tuple[ConfigModel | None, list[Issue]]:
    """Load the config repo at `root`. The model is None when any error was found."""
    loader = Loader(root)
    model = loader.load()
    issues = list(loader.issues)
    if model is not None:
        issues += validate(model)
    if any(i.level == "error" for i in issues):
        return None, issues
    return model, issues


def validate(model: ConfigModel) -> list[Issue]:
    issues: list[Issue] = []
    issues += _check_tree(model)
    issues += _check_repos(model)
    issues += _check_settings(model)
    issues += _check_policies(model)
    return issues


def _issue(node: NodeDef, key: str, message: str) -> Issue:
    return Issue(node.source, node.lines.get(key), message)


def _check_tree(model: ConfigModel) -> list[Issue]:
    issues = []
    for node in model.nodes.values():
        if node.parent is None:
            continue
        parent = model.nodes[node.parent]
        if KIND_RANK[node.kind] <= KIND_RANK[parent.kind]:
            issues.append(
                _issue(node, "kind", f"a {node.kind} cannot sit under a {parent.kind} ({parent.id})")
            )
    default = model.tenant.default_node
    if default is not None:
        tenant = model.nodes[model.tenant.id]
        if default not in model.nodes:
            issues.append(_issue(tenant, "default_node", f"default_node '{default}' is not a node"))
        elif model.nodes[default].kind not in ("team", "project"):
            issues.append(
                _issue(tenant, "default_node", f"default_node '{default}' must be a team or project")
            )
    return issues


def _check_repos(model: ConfigModel) -> list[Issue]:
    issues = []
    owner: dict[str, str] = {}
    for node in model.nodes.values():
        for repo in node.repos:
            key = repo_key(repo)
            if key in owner:
                issues.append(
                    _issue(node, "repos", f"repo {repo} is already assigned to node '{owner[key]}'")
                )
            else:
                owner[key] = node.id
    return issues


def _check_settings(model: ConfigModel) -> list[Issue]:
    issues = []
    for node in model.nodes.values():
        ancestors = model.ancestors(node.id)[:-1]
        for key, setting in node.settings.items():
            where = f"settings.{key}"
            locked_at = next(
                (a for a in ancestors if key in a.settings and a.settings[key].mode == "locked"), None
            )
            if locked_at is not None and not _only_tightens(key, setting):
                issues.append(
                    _issue(node, where, f"{key} is locked at '{locked_at.id}'; '{node.id}' cannot change it")
                )
                continue
            if isinstance(setting, ScalarSetting) and setting.mode == "extendable":
                issues.append(_issue(node, where, f"{key} is a single value; use mode locked or open"))
            if isinstance(setting, CollectionSetting):
                issues += _check_collection(model, node, key, setting, ancestors)
            if isinstance(setting, PolicyExceptionsSetting):
                issues += _check_exceptions(model, node, setting)
    return issues


def _check_exceptions(model: ConfigModel, node: NodeDef, setting: PolicyExceptionsSetting) -> list[Issue]:
    """A policy exception waives policies the config has: a bundle name, or the default decision."""
    issues = []
    for i, exception in enumerate(setting.add):
        for policy in exception.waives:
            if policy != "tempa/default-decision" and policy not in model.policies:
                where = f"settings.policy_exceptions.add[{i}].waives"
                issues.append(_issue(node, where, f"'{policy}' is not a policy bundle of this config"))
    return issues


def _only_tightens(key: str, setting: Setting) -> bool:
    """Guardrails combine strictest-wins, so adding policy bundles or ask/deny rules can never loosen a
    locked level. Removing bundles, or adding allow rules, can."""
    if key == "policies" and isinstance(setting, CollectionSetting):
        return not setting.remove
    if key == PERMISSIONS_KEY and isinstance(setting, PermissionsSetting):
        return not setting.allow
    return False


def _check_collection(
    model: ConfigModel, node: NodeDef, key: str, setting: CollectionSetting, ancestors: list[NodeDef]
) -> list[Issue]:
    issues = []
    where = f"settings.{key}"
    kind = COLLECTION_KEYS[key]
    known = model.assets_of(kind)
    for name in [*setting.add, *setting.remove]:
        if name not in known:
            issues.append(_issue(node, where, f"{key}: '{name}' does not exist in the config repo"))
    for name in setting.remove:
        added_by = next(
            (
                a
                for a in reversed(ancestors)
                if isinstance(a.settings.get(key), CollectionSetting) and name in a.settings[key].add  # type: ignore[union-attr]
            ),
            None,
        )
        if added_by is None:
            issues.append(_issue(node, where, f"{key}: cannot remove '{name}', no level above assigns it"))
        elif added_by.settings[key].mode != "open":
            mode = added_by.settings[key].mode
            issues.append(
                _issue(
                    node,
                    where,
                    f"{key}: cannot remove '{name}', it is {mode} at '{added_by.id}' "
                    "(only open items can be removed)",
                )
            )
    overlap = set(setting.add) & set(setting.remove)
    if overlap:
        issues.append(_issue(node, where, f"{key}: {', '.join(sorted(overlap))} both added and removed"))
    return issues


def _check_policies(model: ConfigModel) -> list[Issue]:
    issues = check_policy_bundles(model.policies)
    if any(i.level == "error" for i in issues):
        return issues
    return issues + _check_rule_metadata(model.policies)


def _check_rule_metadata(bundles: Mapping[str, BundleDef]) -> list[Issue]:
    """The tenant's own bundles annotate every decision rule (`# METADATA`, #677), for the evidence report's
    appendix: a **warning** for now. A subscribed pack's bundles (`packs/...`) are the publisher's, not
    checked here."""
    issues = []
    for bundle in bundles.values():
        folder = bundle.source or "policies/" + bundle.name
        if folder.startswith(PACKS_DIR + "/"):
            continue
        for file, source in sorted(bundle.files.items()):
            issues += metadata_issues(f"{folder}/{file}", source)
    return issues


def check_policy_bundles(bundles: Mapping[str, BundleDef]) -> list[Issue]:
    """Each bundle's modules declare the bundle's package, and all of them compile together (the config repo's
    rule, also for a library pack's bundles)."""
    issues = []
    modules: dict[str, str] = {}
    tests: dict[str, str] = {}
    for bundle in bundles.values():
        folder = bundle.source or "policies/" + bundle.name
        for file, source in bundle.files.items():
            modules[f"{folder}/{file}"] = source
            issues += _check_package(f"{folder}/{file}", source, (bundle.name,))
        for file, source in bundle.tests.items():
            tests[f"{folder}/{file}"] = source
            issues += _check_package(f"{folder}/{file}", source, (bundle.name, f"{bundle.name}_test"))
    if modules:
        issues += compile_modules(modules)
    if modules and not any(i.level == "error" for i in issues):
        issues += _check_wasm(modules)
    if tests and not any(i.level == "error" for i in issues):
        issues += _check_tests(modules, tests)
    return issues


def _check_package(path: str, source: str, allowed: tuple[str, ...]) -> list[Issue]:
    """A rule file's package is its bundle's name; a test file's (`*_test.rego`) may also be `<name>_test`."""
    match = _PACKAGE.search(source)
    if match is None:
        return [Issue(path, 1, "Rego module has no package declaration")]
    if match.group(1).split(".")[0] in allowed:
        return []
    line = source.count("\n", 0, match.start()) + 1
    names = " or ".join(f"'{a}'" for a in allowed)
    return [Issue(path, line, f"package must be {names} to match the bundle folder")]


def _check_tests(modules: dict[str, str], tests: dict[str, str]) -> list[Issue]:
    """The bundles' Rego unit tests compile with OPA (`opa check`, with the rule files they test). A test that
    does not compile is a **warning**: tests never reach a profile. Skipped without an `opa` binary."""
    if wasm.opa_binary() is None:
        return []
    try:
        problems = opa.check(modules | tests)
    except wasm.OpaUnavailable:
        return []
    return [
        Issue(p.file or "policies", p.line, f"Rego test does not compile (opa check): {p.message}", "warning")
        for p in problems
        if p.file is None or p.file in tests
    ]


def _check_wasm(modules: dict[str, str]) -> list[Issue]:
    """The CLI evaluates the bundles from WebAssembly (TEMPA-123), built with `opa build -t wasm`, which is
    stricter than regopy (Rego v1 compile checks, imports per file). What OPA rejects is a **warning**, never
    an error: the config stays valid and goes live, its profiles carry no module, and the CLI keeps asking
    /v1/decide. Skipped without an `opa` binary (`python -m tempa_config validate` says so)."""
    if wasm.opa_binary() is None:
        return []
    prefix = "policies/"
    try:
        wasm.build({path.removeprefix(prefix): source for path, source in modules.items()})
    except wasm.WasmBuildError as exc:
        return [
            Issue(
                f"{prefix}{p.file}" if p.file else "policies",
                p.line,
                f"Rego does not compile to WebAssembly (opa build -t wasm): {p.message}; "
                "no local evaluation for this version, the CLI asks /v1/decide",
                level="warning",
            )
            for p in exc.problems
        ]
    return []
