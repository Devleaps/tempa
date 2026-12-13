"""The policy test runner of a config draft (TEMPA-087): the bundles' Rego unit tests and sample events.

- **Unit tests**: every `*_test.rego` of the bundle (of all bundles without one) with every bundle's rule
  files, through `opa test` (`tempa_config.opa`). Without an `opa` binary they are skipped, with the reason.
- **Sample events** (`tempa_config.samples`): tool events evaluated with the real engine (`policy_engine`,
  with its bash parser) against a node's profile resolved from the draft's validated tree, and from the live
  version next to it. The bundle under test is always evaluated: when the node's profile does not have it,
  it is added for the sample (`added`), so a new bundle can be tried before a node uses it. The node is the
  sample's, else the request's or the samples file's, else the first node whose `policies` setting adds the
  bundle, else the tenant's default node, else the tenant.
- **Regression**: the samples in a bundle's `samples.yaml` run on every change to a draft
  (`regressions`); a failing expectation is a warning on the sample's line.

Samples test the config, so the tenant's kill list is not applied, and PyPI lookups (the package age check
of `uv add` and `pip install`) are off: the engine sees no package metadata, on both sides alike.
"""

import logging
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from policy.evaluation.rego import RegoEvaluator
from tempa_api import policy_engine
from tempa_api.profile import UserContext, resolve
from tempa_api.schema.event import TempaEvent
from tempa_api.schema.profile import PolicyBundle, Profile, Why
from tempa_config import Issue, opa, policy_edit
from tempa_config import samples as samples_format
from tempa_config.model import ConfigModel
from tempa_config.samples import Sample
from tempa_config.wasm import OpaUnavailable

log = logging.getLogger(__name__)

MAX_REQUEST_SAMPLES = 50
MAX_RUN_SAMPLES = 500
"""Samples evaluated in one run (request and samples files together); the rest are left out."""


class OfflineEvaluator(RegoEvaluator):
    """The engine without network lookups: a test run must not depend on PyPI."""

    def _fetch_pypi_metadata(self, package_name: str) -> dict[str, Any] | None:
        return None


draft_evaluators = policy_engine.EvaluatorCache(size=8, factory=OfflineEvaluator)
"""Evaluators of drafts and of the live version for test runs and previews, apart from the cache that
answers developers' decisions (a draft's tree must not push a live version out)."""


@dataclass(frozen=True)
class Side:
    """One side of a comparison: a validated model, the key of its evaluator (one per tree) and the version
    its profiles show."""

    model: ConfigModel
    key: str
    version: str


@dataclass(frozen=True)
class Item:
    """A sample to run: where it comes from and the node it runs against when it names none."""

    sample: Sample
    bundle: str | None
    source: str
    """`request`, or the path of the samples.yaml it is in."""
    line: int | None
    node: str | None


# --- unit tests ---------------------------------------------------------------------------------------------


def unit_tests(files: Mapping[str, bytes], bundle: str | None) -> dict[str, Any]:
    """`opa test` on the bundle's tests (all bundles' for None): a result per test, or why there are none
    (`status` none: no test files; skipped: no opa; error: the modules do not load)."""
    tests = policy_edit.unit_test_files(files, bundle)
    base: dict[str, Any] = {"files": tests, "opa": None, "results": [], "issues": [], "reason": None}
    if not tests:
        return base | {"status": "none", "passed": 0, "failed": 0}
    try:
        run = opa.run_tests(policy_edit.bundle_modules(files, bundle))
    except OpaUnavailable as exc:
        return base | {"status": "skipped", "reason": str(exc), "passed": 0, "failed": 0}
    except subprocess.TimeoutExpired:
        reason = f"opa test took longer than {opa.TIMEOUT_SECONDS}s"
        return base | {"status": "error", "reason": reason, "passed": 0, "failed": 0}
    results = [r.json() for r in run.results]
    passed = sum(1 for r in run.results if r.outcome == "passed")
    failed = sum(1 for r in run.results if r.outcome in ("failed", "error"))
    issues = [
        {"file": p.file or "policies", "line": p.line, "message": p.message, "level": "error"}
        for p in run.problems
    ]
    status = "error" if issues else "failed" if failed else "passed"
    return base | {
        "status": status,
        "opa": run.opa,
        "results": results,
        "issues": issues,
        "passed": passed,
        "failed": failed,
    }


# --- samples ------------------------------------------------------------------------------------------------


def default_node(model: ConfigModel, bundle: str | None) -> str:
    """The first node (tree order) whose `policies` setting adds the bundle, else the tenant's default node,
    else the tenant."""
    for node in model.nodes.values():
        setting = node.settings.get("policies")
        if bundle is not None and setting is not None and bundle in getattr(setting, "add", []):
            return node.id
    default = model.tenant.default_node
    return default if default is not None and default in model.nodes else model.tenant.id


def saved_samples(files: Mapping[str, bytes], bundle: str | None) -> tuple[list[Item], list[Issue]]:
    """The samples of the bundles' samples.yaml files (the config's own bundles; one bundle's for a name),
    and the problems of files that are not valid."""
    items: list[Item] = []
    problems: list[Issue] = []
    for name, path in policy_edit.samples_files(files, bundle):
        try:
            parsed = samples_format.parse(files[path].decode("utf-8"))
        except UnicodeDecodeError:
            problems.append(Issue(path, None, "samples.yaml is not UTF-8 text"))
            continue
        if parsed.file is None:
            problems += [Issue(path, p.line, p.message) for p in parsed.problems]
            continue
        for sample, line in zip(parsed.file.samples, parsed.lines, strict=False):
            items.append(Item(sample, name, path, line, parsed.file.node))
    return items, problems


def event_of(sample: Sample) -> TempaEvent:
    return TempaEvent.model_validate(
        {
            "type": sample.type,
            "harness": "claude-code",
            "harness_version": "policy-test",
            "session_id": "policy-test",
            "cwd": "/workspace",
            "tool": sample.tool_json(),
        }
    )


def _profile(side: Side, node: str, bundle: str | None, now: datetime) -> tuple[Profile, bool]:
    """The node's profile on this side, with the bundle under test added when it does not have it."""
    resolution = resolve(
        side.model, version=side.version, user=UserContext(), repo=None, now=now, node_id=node
    )
    policies = resolution.profile.policies
    names = [b.name for b in policies.bundles]
    if bundle is None or bundle not in side.model.policies or bundle in names:
        return resolution.profile, False
    why = Why(node=resolution.node.dotted_path, mode="open", version=side.version)
    added = policies.model_copy(update={"bundles": [*policies.bundles, PolicyBundle(name=bundle, why=why)]})
    return resolution.profile.model_copy(update={"policies": added}), True


def evaluate(side: Side, item: Item, node: str, *, trace: bool, now: datetime) -> dict[str, Any]:
    """The sample's decision on one side, with the profile's bundles (and the trace when asked)."""
    if node not in side.model.nodes:
        return {"error": f"no node '{node}' in this version", "node": node}
    profile, added = _profile(side, node, item.bundle, now)
    event = event_of(item.sample)
    decision = policy_engine.decide(
        event, profile, side.model.policies, cache=draft_evaluators, key=side.key
    ).model_dump(mode="json")
    out = decision | {
        "node": node,
        "bundles": [b.name for b in profile.policies.bundles],
        "added": item.bundle if added else None,
    }
    if trace:
        out["trace"] = policy_engine.trace(
            event, profile, side.model.policies, cache=draft_evaluators, key=side.key
        )
    return out


def _node(model: ConfigModel | None, item: Item, request_node: str | None) -> str:
    if item.sample.node is not None:
        return item.sample.node
    if request_node is not None:
        return request_node
    if item.node is not None:
        return item.node
    return default_node(model, item.bundle) if model is not None else ""


def run_samples(
    draft: Side | None,
    live: Side | None,
    items: Sequence[Item],
    *,
    node: str | None = None,
    trace: bool = False,
    draft_error: str | None = None,
) -> list[dict[str, Any]]:
    """Each sample on the draft and on live: decisions side by side, whether the draft meets the sample's
    expectations (`status` passed, failed, ran when it expects nothing, error) and whether the draft decides
    differently from live (`changed`)."""
    now = datetime.now(UTC)
    out = []
    for item in items[:MAX_RUN_SAMPLES]:
        target = _node(draft.model if draft else live.model if live else None, item, node)
        on_draft = (
            evaluate(draft, item, target, trace=trace, now=now)
            if draft is not None
            else {"error": draft_error or "the draft has errors: fix them to evaluate samples"}
        )
        on_live = evaluate(live, item, target, trace=trace, now=now) if live is not None else None
        failures = samples_format.failures(item.sample, on_draft) if "error" not in on_draft else []
        status = (
            "error"
            if "error" in on_draft
            else "failed"
            if failures
            else "passed"
            if samples_format.expects(item.sample)
            else "ran"
        )
        changed = (
            on_live is not None
            and "error" not in on_draft
            and "error" not in on_live
            and _outcome(on_draft) != _outcome(on_live)
        )
        out.append(
            {
                "name": item.sample.name,
                "bundle": item.bundle,
                "source": item.source,
                "line": item.line,
                "label": item.sample.label(),
                "sample": samples_format.dump_sample(item.sample),
                "node": target,
                "draft": on_draft,
                "live": on_live,
                "status": status,
                "failures": failures,
                "changed": changed,
            }
        )
    return out


def _outcome(decision: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        decision.get("decision"),
        decision.get("reason"),
        decision.get("guidance"),
        tuple(decision.get("policy_ids") or ()),
    )


def summary(results: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {s: sum(1 for r in results if r["status"] == s) for s in ("passed", "failed", "ran", "error")}
    return counts | {"changed": sum(1 for r in results if r["changed"])}


def regressions(model: ConfigModel, files: Mapping[str, bytes], key: str) -> list[Issue]:
    """The draft's own samples.yaml files run against its tree: a warning per sample that fails its
    expectations or cannot run (on its line)."""
    items, _ = saved_samples(files, None)  # format problems are the validator's errors already
    if not items:
        return []
    side = Side(model, key, key)
    try:
        results = run_samples(side, None, items)
    except Exception as exc:  # a sample the engine cannot take must never stop a draft from saving
        log.exception("samples of a draft could not run")
        return [Issue("policies", None, f"the samples could not run: {exc}", "warning")]
    issues = []
    for result in results:
        if result["status"] == "failed":
            message = f"sample '{result['name']}' fails: {'; '.join(result['failures'])}"
        elif result["status"] == "error":
            message = f"sample '{result['name']}' does not run: {result['draft']['error']}"
        else:
            continue
        issues.append(Issue(result["source"], result["line"], message, "warning"))
    return issues
